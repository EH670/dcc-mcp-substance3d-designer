"""Headless Blender Cycles OptiX PBR Lookdev Studio for dcc-mcp-substance3d-designer.

Zero-GUI, zero-third-party-dep wrapper around ``lookdev_blender_worker.py`` using the
package's owned process-tree supervisor (``run_artifact_command``), SD official view3d
HDRIs/meshes, and SHA-256 verified manifest publication.
"""

from __future__ import annotations

import math
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .graph_authoring import GraphAuthoringError
from .offline_artifacts import _destination, _file, _publish, _sha, resolve_designer_bin_dir
from .render_process import run_artifact_command

_VALID_SHOTS = ("matball", "cylinder", "cloth", "macro", "hdri_cmp", "top_tile", "silhouette", "diag_split")
_VALID_PRESETS = ("fast", "audit")
_VALID_VIEW_TRANSFORMS = ("AgX", "Khronos PBR Neutral", "Filmic", "Standard")
_DEFAULT_BLENDER_PATHS = (
    r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 5.0\blender.exe",
    r"C:\Program Files\Blender Foundation\Blender 4.5\blender.exe",
    "/Applications/Blender.app/Contents/MacOS/Blender",
    "/usr/bin/blender",
)


def resolve_blender_executable() -> Path:
    configured = os.environ.get("DCC_MCP_BLENDER_BIN")
    if configured:
        path = Path(configured).expanduser().resolve()
        if path.is_file():
            return path
        raise GraphAuthoringError("Configured DCC_MCP_BLENDER_BIN does not exist", "LOOKDEV_BLENDER_UNAVAILABLE")
    for candidate in _DEFAULT_BLENDER_PATHS:
        path = Path(candidate)
        if path.is_file():
            return path.resolve()
    found = shutil.which("blender")
    if found:
        return Path(found).resolve()
    raise GraphAuthoringError(
        "Blender executable not found; install Blender 4.5+/5.x or set DCC_MCP_BLENDER_BIN",
        "LOOKDEV_BLENDER_UNAVAILABLE",
    )


def resolve_sd_view3d_dir() -> Path:
    configured = os.environ.get("DCC_MCP_SUBSTANCE3D_DESIGNER_VIEW3D")
    if configured:
        path = Path(configured).expanduser().resolve()
        if path.is_dir():
            return path
        raise GraphAuthoringError(
            "Configured DCC_MCP_SUBSTANCE3D_DESIGNER_VIEW3D does not exist",
            "LOOKDEV_ASSETS_UNAVAILABLE",
        )
    bin_dir = resolve_designer_bin_dir()
    if bin_dir is not None:
        for candidate in (
            bin_dir / "resources" / "view3d",
            bin_dir.parent / "Resources" / "view3d",
        ):
            if candidate.is_dir():
                return candidate
    for fallback in (
        Path(r"C:\Program Files\Adobe\Adobe Substance 3D Designer\resources\view3d"),
        Path("/Applications/Adobe Substance 3D Designer.app/Contents/Resources/view3d"),
    ):
        if fallback.is_dir():
            return fallback
    raise GraphAuthoringError(
        "Substance 3D Designer view3d assets directory not found; set DCC_MCP_SUBSTANCE3D_DESIGNER_VIEW3D",
        "LOOKDEV_ASSETS_UNAVAILABLE",
    )


def render_lookdev(
    maps_dir: str,
    output_dir: str,
    preset: str = "fast",
    shots: list[str] | None = None,
    normal_format: str = "dx",
    disp_scale: float = 0.022,
    normal_blend: float = 0.35,
    ao_strength: float = 0.18,
    roughness_offset: float = 0.0,
    samples: int = 96,
    resolution: int = 1024,
    view_transform: str = "AgX",
    exposure: float = 0.0,
    uv_wrap: float = 3.0,
    top_tile_repeat: float = 4.0,
    timeout_seconds: int = 300,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Render physically based headless Cycles OptiX lookdev shots using SD official HDRIs and meshes."""
    maps_path = Path(maps_dir).expanduser().resolve()
    if not maps_path.is_dir():
        raise GraphAuthoringError("maps_dir does not exist or is not a directory", "INVALID_LOOKDEV_REQUEST")
    recognized_stems = {
        "basecolor",
        "base_color",
        "albedo",
        "diffuse",
        "normal",
        "normal_dx",
        "normal_gl",
        "height",
        "displacement",
        "disp",
        "roughness",
    }
    recognized_exts = {".png", ".exr", ".tif", ".tiff", ".jpg"}
    if not any(
        p.is_file() and p.stem.lower() in recognized_stems and p.suffix.lower() in recognized_exts
        for p in maps_path.iterdir()
    ):
        raise GraphAuthoringError("maps_dir contains no recognized PBR texture maps", "INVALID_LOOKDEV_REQUEST")

    if preset not in _VALID_PRESETS:
        raise GraphAuthoringError("preset must be 'fast' or 'audit'", "INVALID_LOOKDEV_REQUEST")
    if shots is not None:
        if not isinstance(shots, list) or not 1 <= len(shots) <= len(_VALID_SHOTS):
            raise GraphAuthoringError(
                "shots must be a nonempty list of valid shot identifiers", "INVALID_LOOKDEV_REQUEST"
            )
        invalid = [s for s in shots if not isinstance(s, str) or s.strip().lower() not in _VALID_SHOTS]
        if invalid:
            raise GraphAuthoringError(f"Unsupported lookdev shot(s): {invalid}", "INVALID_LOOKDEV_REQUEST")
        shot_csv = ",".join(s.strip().lower() for s in shots)
    else:
        shot_csv = ""

    if normal_format not in ("dx", "gl"):
        raise GraphAuthoringError("normal_format must be 'dx' or 'gl'", "INVALID_LOOKDEV_REQUEST")
    if view_transform not in _VALID_VIEW_TRANSFORMS:
        raise GraphAuthoringError("Unsupported view_transform", "INVALID_LOOKDEV_REQUEST")
    for pname, pval, lo, hi, strict_lo in (
        ("disp_scale", disp_scale, 0.0, 1.0, False),
        ("normal_blend", normal_blend, 0.0, 2.0, False),
        ("ao_strength", ao_strength, 0.0, 1.0, False),
        ("roughness_offset", roughness_offset, -1.0, 1.0, False),
        ("exposure", exposure, -6.0, 6.0, False),
        ("uv_wrap", uv_wrap, 0.25, 16.0, False),
        ("top_tile_repeat", top_tile_repeat, 1.0, 12.0, False),
    ):
        if isinstance(pval, bool) or not isinstance(pval, (int, float)) or not math.isfinite(float(pval)):
            raise GraphAuthoringError(f"{pname} must be a finite number", "INVALID_LOOKDEV_REQUEST")
        fval = float(pval)
        if (fval <= lo if strict_lo else fval < lo) or fval > hi:
            bracket = "(" if strict_lo else "["
            raise GraphAuthoringError(f"{pname} must be within {bracket}{lo}, {hi}]", "INVALID_LOOKDEV_REQUEST")
    if type(samples) is not int or not 16 <= samples <= 512:
        raise GraphAuthoringError("samples must be an integer in 16..512", "INVALID_LOOKDEV_REQUEST")
    if type(resolution) is not int or resolution not in (512, 768, 1024, 1536, 2048):
        raise GraphAuthoringError("resolution must be one of 512, 768, 1024, 1536, 2048", "INVALID_LOOKDEV_REQUEST")
    if type(timeout_seconds) is not int or not 10 <= timeout_seconds <= 600:
        raise GraphAuthoringError("timeout_seconds must be an integer in 10..600", "INVALID_RENDER_TIMEOUT")

    blender_exe = resolve_blender_executable()
    view3d_dir = resolve_sd_view3d_dir()
    worker_script = Path(__file__).resolve().parent / "lookdev_blender_worker.py"
    if not worker_script.is_file():
        raise GraphAuthoringError("Internal lookdev worker script is missing", "LOOKDEV_WORKER_MISSING")

    destination = _destination(output_dir, overwrite=overwrite)
    with tempfile.TemporaryDirectory(prefix=".designer-lookdev-", dir=destination.parent) as temporary:
        staging = Path(temporary) / "lookdev"
        staging.mkdir()
        command = [
            str(blender_exe),
            "-b",
            "--python",
            str(worker_script),
            "--",
            "--maps-dir",
            str(maps_path),
            "--out-dir",
            str(staging),
            "--sd-view3d-dir",
            str(view3d_dir),
            "--preset",
            preset,
            "--normal-format",
            normal_format,
            "--disp-scale",
            str(float(disp_scale)),
            "--normal-blend",
            str(float(normal_blend)),
            "--ao-strength",
            str(float(ao_strength)),
            "--roughness-offset",
            str(float(roughness_offset)),
            "--samples",
            str(samples),
            "--res",
            str(resolution),
            "--view-transform",
            view_transform,
            "--exposure",
            str(float(exposure)),
            "--uv-wrap",
            str(float(uv_wrap)),
            "--top-tile-repeat",
            str(float(top_tile_repeat)),
        ]
        if shot_csv:
            command.extend(["--shots", shot_csv])

        log_path = staging / "lookdev.log"
        run_artifact_command(command, log_path, timeout=timeout_seconds)
        rendered_pngs = sorted(p for p in staging.iterdir() if p.is_file() and p.suffix.lower() == ".png")
        if not rendered_pngs:
            raise GraphAuthoringError("Headless lookdev renderer produced no PNG images", "LOOKDEV_OUTPUT_MISSING")

        files = [_file(p) for p in rendered_pngs]
        receipt = {
            "schema": "dcc-mcp.designer-lookdev.v1",
            "maps_dir": str(maps_path),
            "preset": preset,
            "shots_requested": shots if shots is not None else preset,
            "normal_format": normal_format,
            "disp_scale": float(disp_scale),
            "normal_blend": float(normal_blend),
            "ao_strength": float(ao_strength),
            "roughness_offset": float(roughness_offset),
            "samples": samples,
            "resolution": resolution,
            "view_transform": view_transform,
            "exposure": float(exposure),
            "uv_wrap": float(uv_wrap),
            "top_tile_repeat": float(top_tile_repeat),
            "blender": {"path": str(blender_exe), "sha256": _sha(blender_exe)},
            "sd_view3d_dir": str(view3d_dir),
            "files": files,
            "route": "headless Blender Cycles OptiX + SD view3d assets",
        }
        return _publish(staging, destination, receipt, overwrite=overwrite)
