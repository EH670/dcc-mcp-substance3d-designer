"""Render headless Cycles OptiX PBR lookdev shots using installed Blender and SD view3d assets."""

from __future__ import annotations

from dcc_mcp_core.skill import run_main, skill_entry

from dcc_mcp_substance3d_designer.lookdev_artifacts import render_lookdev
from dcc_mcp_substance3d_designer.skill_support import typed_result


@skill_entry
def main(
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
    exposure: float = 0.25,
    uv_wrap: float = 3.0,
    top_tile_repeat: float = 3.5,
    timeout_seconds: int = 300,
    overwrite: bool = False,
    **_kwargs,
):
    return typed_result(
        "Rendered headless Cycles OptiX PBR lookdev suite",
        render_lookdev,
        maps_dir,
        output_dir,
        preset,
        shots,
        normal_format,
        disp_scale,
        normal_blend,
        ao_strength,
        roughness_offset,
        samples,
        resolution,
        view_transform,
        exposure,
        uv_wrap,
        top_tile_repeat,
        timeout_seconds,
        overwrite,
    )


if __name__ == "__main__":
    run_main(main)
