"""Tests for headless lookdev rendering and SD 16.x / MCP bug fixes."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import zlib
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS

import pytest
import yaml

from dcc_mcp_substance3d_designer import (
    graph_authoring,
    graph_evaluation,
    graph_modules,
    lookdev_artifacts,
    offline_artifacts,
)
from dcc_mcp_substance3d_designer.graph_authoring import GraphAuthoringError


def _fake_png(width: int = 16, height: int = 16) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    row = b"\x00" + b"\x80" * (width * 3)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b"")
    )


@pytest.fixture
def lookdev_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    maps_dir = tmp_path / "maps"
    maps_dir.mkdir()
    (maps_dir / "basecolor.png").write_bytes(_fake_png())
    (maps_dir / "normal.png").write_bytes(_fake_png())

    blender = tmp_path / "blender.exe"
    blender.write_bytes(b"fake-blender-binary")
    view3d = tmp_path / "view3d"
    view3d.mkdir()

    monkeypatch.setenv("DCC_MCP_BLENDER_BIN", str(blender))
    monkeypatch.setenv("DCC_MCP_SUBSTANCE3D_DESIGNER_VIEW3D", str(view3d))
    return {"maps_dir": maps_dir, "out_dir": tmp_path / "lookdev_out", "blender": blender, "view3d": view3d}


def test_render_lookdev_publishes_verified_manifest_and_supports_overwrite(
    lookdev_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_commands: list[list[str]] = []

    def fake_run(command: list[str], log: Path, timeout: int = 300) -> None:
        captured_commands.append(command)
        out_dir = Path(command[command.index("--out-dir") + 1])
        (out_dir / "04_macro_logo_true_disp.png").write_bytes(_fake_png(32, 24))
        (out_dir / "lookdev_contact_sheet.png").write_bytes(_fake_png(64, 48))
        log.write_text("fake cycles optix render ok\n", encoding="utf-8")

    monkeypatch.setattr(lookdev_artifacts, "run_artifact_command", fake_run)

    result = lookdev_artifacts.render_lookdev(
        maps_dir=str(lookdev_env["maps_dir"]),
        output_dir=str(lookdev_env["out_dir"]),
        preset="fast",
        shots=["macro", "top_tile", "diag_split"],
        samples=64,
        resolution=1024,
    )
    assert len(captured_commands) == 1
    cmd = captured_commands[0]
    assert "--preset" in cmd and cmd[cmd.index("--preset") + 1] == "fast"
    assert "--shots" in cmd and cmd[cmd.index("--shots") + 1] == "macro,top_tile,diag_split"
    assert "--exposure" in cmd and cmd[cmd.index("--exposure") + 1] == "0.0"

    manifest_path = Path(result["manifest_path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema"] == "dcc-mcp.designer-lookdev.v1"
    assert manifest["exposure"] == 0.0
    assert len(manifest["files"]) == 2
    for item in manifest["files"]:
        rendered = Path(result["output_dir"]) / item["file"]
        assert hashlib.sha256(rendered.read_bytes()).hexdigest() == item["sha256"]

    # Default overwrite=False rejects existing output directory before launching Blender.
    with pytest.raises(GraphAuthoringError) as exc_info:
        lookdev_artifacts.render_lookdev(
            maps_dir=str(lookdev_env["maps_dir"]),
            output_dir=str(lookdev_env["out_dir"]),
        )
    assert exc_info.value.code == "OUTPUT_EXISTS"

    # overwrite=True atomically replaces the existing directory.
    second = lookdev_artifacts.render_lookdev(
        maps_dir=str(lookdev_env["maps_dir"]),
        output_dir=str(lookdev_env["out_dir"]),
        overwrite=True,
    )
    assert Path(second["manifest_path"]).is_file()
    assert len(captured_commands) == 2


@pytest.mark.parametrize(
    "kwargs,expected_code",
    [
        ({"preset": "ultra"}, "INVALID_LOOKDEV_REQUEST"),
        ({"shots": ["unknown_cam"]}, "INVALID_LOOKDEV_REQUEST"),
        ({"shots": []}, "INVALID_LOOKDEV_REQUEST"),
        ({"normal_format": "vulkan"}, "INVALID_LOOKDEV_REQUEST"),
        ({"samples": 8}, "INVALID_LOOKDEV_REQUEST"),
        ({"resolution": 3000}, "INVALID_LOOKDEV_REQUEST"),
        ({"uv_wrap": 0.0}, "INVALID_LOOKDEV_REQUEST"),
        ({"uv_wrap": 0.1}, "INVALID_LOOKDEV_REQUEST"),
        ({"top_tile_repeat": 0.0}, "INVALID_LOOKDEV_REQUEST"),
        ({"top_tile_repeat": 0.5}, "INVALID_LOOKDEV_REQUEST"),
        ({"disp_scale": float("nan")}, "INVALID_LOOKDEV_REQUEST"),
        ({"exposure": float("inf")}, "INVALID_LOOKDEV_REQUEST"),
        ({"ao_strength": True}, "INVALID_LOOKDEV_REQUEST"),
        ({"timeout_seconds": 5}, "INVALID_RENDER_TIMEOUT"),
    ],
)
def test_render_lookdev_rejects_invalid_arguments_before_process(
    lookdev_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, kwargs: dict, expected_code: str
) -> None:
    monkeypatch.setattr(
        lookdev_artifacts, "run_artifact_command", lambda *_a, **_kw: pytest.fail("Should fail in preflight")
    )
    with pytest.raises(GraphAuthoringError) as exc_info:
        lookdev_artifacts.render_lookdev(
            maps_dir=str(lookdev_env["maps_dir"]),
            output_dir=str(lookdev_env["out_dir"]),
            **kwargs,
        )
    assert exc_info.value.code == expected_code


def test_resolve_sd_view3d_fails_closed_when_env_invalid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DCC_MCP_SUBSTANCE3D_DESIGNER_VIEW3D", str(tmp_path / "missing_view3d"))
    with pytest.raises(GraphAuthoringError) as exc_info:
        lookdev_artifacts.resolve_sd_view3d_dir()
    assert exc_info.value.code == "LOOKDEV_ASSETS_UNAVAILABLE"


def test_render_lookdev_accepts_case_insensitive_and_gl_displacement_stems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    maps_dir = tmp_path / "maps_upper"
    maps_dir.mkdir()
    (maps_dir / "Diffuse.PNG").write_bytes(_fake_png())
    (maps_dir / "Normal_GL.PNG").write_bytes(_fake_png())
    (maps_dir / "Displacement.EXR").write_bytes(b"fake-exr")

    blender = tmp_path / "blender.exe"
    blender.write_bytes(b"fake")
    view3d = tmp_path / "view3d"
    view3d.mkdir()
    monkeypatch.setenv("DCC_MCP_BLENDER_BIN", str(blender))
    monkeypatch.setenv("DCC_MCP_SUBSTANCE3D_DESIGNER_VIEW3D", str(view3d))

    captured: list[list[str]] = []

    def fake_run(command: list[str], log: Path, timeout: int = 300) -> None:
        captured.append(command)
        out_dir = Path(command[command.index("--out-dir") + 1])
        (out_dir / "06_topdown_4x4_tiling.png").write_bytes(_fake_png(16, 16))
        log.write_text("ok\n", encoding="utf-8")

    monkeypatch.setattr(lookdev_artifacts, "run_artifact_command", fake_run)
    res = lookdev_artifacts.render_lookdev(maps_dir=str(maps_dir), output_dir=str(tmp_path / "out"))
    cmd = captured[0]
    assert cmd[cmd.index("--top-tile-repeat") + 1] == "4.0"
    manifest = json.loads(Path(res["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["top_tile_repeat"] == 4.0


def test_render_lookdev_fails_when_worker_produces_no_png(
    lookdev_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def empty_run(_command: list[str], log: Path, timeout: int = 300) -> None:
        log.write_text("rendered nothing\n", encoding="utf-8")

    monkeypatch.setattr(lookdev_artifacts, "run_artifact_command", empty_run)
    with pytest.raises(GraphAuthoringError) as exc_info:
        lookdev_artifacts.render_lookdev(
            maps_dir=str(lookdev_env["maps_dir"]),
            output_dir=str(lookdev_env["out_dir"]),
        )
    assert exc_info.value.code == "LOOKDEV_OUTPUT_MISSING"
    assert not lookdev_env["out_dir"].exists()


def test_render_lookdev_registered_in_both_skills_tools_yaml() -> None:
    pkg_dir = Path(lookdev_artifacts.__file__).resolve().parent
    for skill in ("designer-offline", "designer-session"):
        tools = yaml.safe_load((pkg_dir / "skills" / skill / "tools.yaml").read_text(encoding="utf-8"))["tools"]
        matching = [tool for tool in tools if tool["name"] == "render_lookdev"]
        assert len(matching) == 1
        assert matching[0]["execution"] == "async"
        props = matching[0]["input_schema"]["properties"]
        assert "maps_dir" in matching[0]["input_schema"]["required"]
        assert "output_dir" in matching[0]["input_schema"]["required"]
        assert "diag_split" in props["shots"]["items"]["enum"]
        assert props["shots"]["maxItems"] == 8
        assert props["shots"]["uniqueItems"] is True
        assert props["exposure"]["default"] == 0.0
        assert props["top_tile_repeat"]["default"] == 4.0


def test_lookdev_worker_cli_validation_case_insensitive_maps_and_studio_invariants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    monkeypatch.setitem(sys.modules, "bpy", ModuleType("bpy"))
    monkeypatch.setitem(sys.modules, "mathutils", ModuleType("mathutils"))
    if "numpy" not in sys.modules:
        monkeypatch.setitem(sys.modules, "numpy", ModuleType("numpy"))
    worker = importlib.import_module("dcc_mcp_substance3d_designer.lookdev_blender_worker")
    worker = importlib.reload(worker)

    # 1. Case-insensitive map lookup (cross-platform parity with lookdev_artifacts)
    maps = tmp_path / "case_maps"
    maps.mkdir()
    (maps / "BaseColor.PNG").write_bytes(_fake_png())
    (maps / "Normal_GL.PNG").write_bytes(_fake_png())
    assert Path(worker.find_map(str(maps), ["basecolor"])).name == "BaseColor.PNG"
    assert Path(worker.find_map(str(maps), ["normal", "normal_gl"])).name == "Normal_GL.PNG"

    # 2. Worker CLI validation rejects degenerate/nonfinite values and unknown shots
    base_argv = ["--maps-dir", str(maps), "--out-dir", str(tmp_path / "o"), "--sd-view3d-dir", str(tmp_path)]
    assert worker.validate_args(worker.parse_args(base_argv)) == set(worker.PRESET_MAP["audit"].split(","))
    for bad in (
        ["--uv-wrap", "0"],
        ["--top-tile-repeat", "-1"],
        ["--disp-scale", "nan"],
        ["--res", "16"],
        ["--samples", "0"],
        ["--shots", "nonexistent_cam"],
    ):
        with pytest.raises(SystemExit):
            worker.validate_args(worker.parse_args([*base_argv, *bad]))

    # 3. Studio calibration & Cycles/Blender 4.5+ regression invariants
    src = Path(worker.__file__).read_text(encoding="utf-8")
    assert 'n_disp.space = "WORLD"' in src
    assert "transform_apply(location=False, rotation=False, scale=True)" in src
    assert '"StudioFloor_Mat"' in src
    assert "flag.visible_shadow = False" in src
    assert "sp.visible_diffuse = False" in src
    assert "before = set(bpy.context.scene.objects)" in src
    assert 'hasattr(mod, "use_adaptive_subdivision")' in src
    assert "scene.cycles.use_denoising = False" in src
    assert '"METAL"' in src
    assert '"Filmic"' in src


def test_offline_max_bytes_supports_8k_16bit_maps_and_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert offline_artifacts._MAX_BYTES == 512 * 1024 * 1024

    target = tmp_path / "existing_dir"
    target.mkdir()
    (target / "stale.txt").write_text("old", encoding="utf-8")

    with pytest.raises(GraphAuthoringError) as exc_info:
        offline_artifacts._destination(str(target), overwrite=False)
    assert exc_info.value.code == "OUTPUT_EXISTS"

    resolved = offline_artifacts._destination(str(target), overwrite=True)
    assert resolved == target.resolve()

    bin_dir = tmp_path / "designer_bin"
    bin_dir.mkdir()
    exe_name = "sbsrender.exe" if os.name == "nt" else "sbsrender"
    exe_path = bin_dir / exe_name
    exe_path.write_bytes(b"fake-sbsrender")
    monkeypatch.setenv("DCC_MCP_SUBSTANCE3D_DESIGNER_BIN", str(bin_dir))
    assert offline_artifacts.resolve_designer_bin_dir() == bin_dir.resolve()
    assert offline_artifacts.installed_tool("sbsrender") == exe_path.resolve()


def test_import_resource_uses_sd16_copied_and_linked_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bitmap = tmp_path / "grain.png"
    bitmap.write_bytes(_fake_png())
    received: list[object] = []

    embed_cls = NS(Linked=NS(name="Linked"), CopiedAndLinked=NS(name="CopiedAndLinked"))
    sdresource = ModuleType("sd.api.sdresource")
    sdresource.EmbedMethod = embed_cls
    sdresourcebitmap = ModuleType("sd.api.sdresourcebitmap")
    sdresourcebitmap.SDResourceBitmap = NS(
        sNewFromFile=lambda _pkg, _path, method: (
            received.append(method) or NS(getUrl=lambda: "pkg:///grain", getIdentifier=lambda: "grain")
        )
    )
    monkeypatch.setitem(sys.modules, "sd.api.sdresource", sdresource)
    monkeypatch.setitem(sys.modules, "sd.api.sdresourcebitmap", sdresourcebitmap)
    monkeypatch.setattr(graph_authoring, "active_package", lambda: NS())

    result = graph_authoring.import_resource(str(bitmap), "bitmap", embed=True)
    assert received == [embed_cls.CopiedAndLinked]
    assert result["embedded"] is True
    assert result["embed_method"] == "CopiedAndLinked"


def test_close_package_force_and_export_sbsar_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unloaded: list[object] = []
    pkg = NS(getFilePath=lambda: str(tmp_path / "mat.sbs"), isModified=lambda: True)
    mgr = NS(unloadUserPackage=lambda p: unloaded.append(p) or True)
    monkeypatch.setattr(graph_authoring, "active_package", lambda: pkg)
    monkeypatch.setattr(graph_authoring, "package_manager", lambda: mgr)

    with pytest.raises(GraphAuthoringError) as exc_info:
        graph_authoring.close_package(force=False)
    assert exc_info.value.code == "PACKAGE_MODIFIED"

    closed = graph_authoring.close_package(force=True)
    assert closed["closed"] is True
    assert closed["discarded_changes"] is True
    assert unloaded == [pkg]

    sbsar = tmp_path / "mat.sbsar"
    sbsar.write_bytes(b"old-sbsar")

    def fake_export(_pkg: object, dest: str) -> bool:
        Path(dest).write_bytes(b"new-sbsar")
        return True

    exporter_mod = ModuleType("sd.api.sbs.sdsbsarexporter")
    exporter_mod.SDSBSARExporter = NS(sNew=lambda: NS(exportPackageToSBSAR=fake_export))
    monkeypatch.setitem(sys.modules, "sd.api.sbs.sdsbsarexporter", exporter_mod)

    with pytest.raises(GraphAuthoringError) as exc_info2:
        graph_authoring.export_sbsar(str(sbsar), overwrite=False)
    assert exc_info2.value.code == "SBSAR_ALREADY_EXISTS"

    exported = graph_authoring.export_sbsar(str(sbsar), overwrite=True)
    assert exported["overwritten"] is True
    assert sbsar.read_bytes() == b"new-sbsar"


def test_resolution_budget_accepts_8192_and_relative_to_parent_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    sdprop = ModuleType("sd.api.sdproperty")
    sdprop.SDPropertyCategory = NS(Input="Input")
    monkeypatch.setitem(sys.modules, "sd.api.sdproperty", sdprop)

    node = NS(
        getPropertyFromId=lambda *_a: object(),
        getPropertyGraph=lambda _p: None,
        getPropertyValue=lambda _p: [0, 0],
        getPropertyInheritanceMethod=lambda _p: NS(name="RelativeToParent"),
    )
    graph = NS(
        getPropertyFromId=lambda *_a: object(),
        getPropertyInheritanceMethod=lambda _p: NS(name="RelativeToParent"),
        getPropertyValue=lambda _p: [0, 0],
        getNodes=lambda: [node],
    )
    graph_evaluation.validate_resolution_budget(graph, 8192)

    graph.getPropertyValue = lambda _p: [1, 0]
    with pytest.raises(GraphAuthoringError):
        graph_evaluation.validate_resolution_budget(graph, 8192)


def test_list_node_modules_falls_back_when_no_active_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        graph_modules,
        "checked_graph",
        lambda *_a, **_kw: (_ for _ in ()).throw(GraphAuthoringError("No active graph", "NO_ACTIVE_GRAPH")),
    )
    monkeypatch.setattr(graph_modules, "module_capabilities", lambda: {"has_module_mgr": True})
    sdgraph_mod = ModuleType("sd.api.sdgraph")
    sdgraph_mod.SDGraph = type("SDGraph", (), {})
    monkeypatch.setitem(sys.modules, "sd.api.sdgraph", sdgraph_mod)
    monkeypatch.setattr(graph_authoring, "package_manager", lambda: NS(getUserPackages=lambda: []))

    result = graph_modules.list_node_modules()
    assert result["graph_uid"] is None
    assert result["capabilities"] == {"has_module_mgr": True}
    assert result["items"] == []
