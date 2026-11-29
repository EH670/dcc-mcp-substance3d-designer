"""Blender 5.x Cycles OptiX headless PBR lookdev worker for dcc-mcp-substance3d-designer.

Executed inside Blender (`blender -b --python lookdev_blender_worker.py -- ...`).
Uses Blender's bundled numpy + bpy only (zero Pillow/third-party deps) to render up to
8 calibrated studio/diagnostic views + labeled contact sheet (external HUD) + 2x2 EV-locked
4-HDRI calibration matrix + 2x2 Disp-Only/Disp+Normal/BaseColor/Roughness AOV diagnostics.
"""

from __future__ import annotations

import argparse
import math
import os
import struct
import sys
import time
import zlib

import bpy
import mathutils
import numpy as np

PRESET_MAP = {
    "fast": "top_tile,macro,hdri_cmp",
    "audit": "matball,cylinder,cloth,macro,hdri_cmp,top_tile,silhouette,diag_split",
}

# Measured world-space UV meters-per-unit for Substance 3D Designer official view3d shapes
_SD_MESH_UV_SCALE = {
    "Mat Ball.FBX": (2.4561, 2.4553),
    "Rounded Cylinder.fbx": (0.9888, 1.0000),
    "Cloth.fbx": (1.0174, 1.0269),
}

_HDRI_PHOTO_CACHE: dict[str, tuple[float, float, float]] = {}


def parse_args(argv):
    p = argparse.ArgumentParser(description="Blender Cycles OptiX Lookdev Worker")
    p.add_argument("--maps-dir", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--sd-view3d-dir", required=True)
    p.add_argument("--preset", choices=["fast", "audit"], default="audit")
    p.add_argument("--shots", default="")
    p.add_argument("--normal-format", choices=["dx", "gl"], default="dx")
    p.add_argument("--disp-scale", type=float, default=0.022)
    p.add_argument("--normal-blend", type=float, default=0.35)
    p.add_argument("--ao-strength", type=float, default=0.18)
    p.add_argument("--roughness-offset", type=float, default=0.0)
    p.add_argument("--samples", type=int, default=96)
    p.add_argument("--res", type=int, default=1024)
    p.add_argument("--view-transform", default="AgX")
    p.add_argument("--exposure", type=float, default=0.0)
    p.add_argument("--uv-wrap", type=float, default=3.0)
    p.add_argument("--top-tile-repeat", type=float, default=4.0)
    return p.parse_args(argv)


_VALID_SHOTS = frozenset(("matball", "cylinder", "cloth", "macro", "hdri_cmp", "top_tile", "silhouette", "diag_split"))


def validate_args(args) -> set[str]:
    if not (64 <= args.res <= 4096):
        raise SystemExit(f"[Lookdev] Invalid --res {args.res}: must be in [64, 4096]")
    if not (1 <= args.samples <= 4096):
        raise SystemExit(f"[Lookdev] Invalid --samples {args.samples}: must be in [1, 4096]")
    for name, val, lo, hi, strict_lo in (
        ("--disp-scale", args.disp_scale, 0.0, 1.0, False),
        ("--normal-blend", args.normal_blend, 0.0, 2.0, False),
        ("--ao-strength", args.ao_strength, 0.0, 1.0, False),
        ("--roughness-offset", args.roughness_offset, -1.0, 1.0, False),
        ("--exposure", args.exposure, -6.0, 6.0, False),
        ("--uv-wrap", args.uv_wrap, 0.0, 16.0, True),
        ("--top-tile-repeat", args.top_tile_repeat, 0.0, 12.0, True),
    ):
        if not math.isfinite(val) or (val <= lo if strict_lo else val < lo) or val > hi:
            br = "(" if strict_lo else "["
            raise SystemExit(f"[Lookdev] Invalid {name} {val}: must be finite and within {br}{lo}, {hi}]")
    shot_str = args.shots.strip() if args.shots.strip() else PRESET_MAP[args.preset]
    want = {s.strip().lower() for s in shot_str.split(",") if s.strip()}
    unknown = sorted(want - _VALID_SHOTS)
    if not want or unknown:
        raise SystemExit(f"[Lookdev] Invalid --shots {unknown or shot_str!r}: valid={sorted(_VALID_SHOTS)}")
    return want


def find_map(maps_dir: str, candidates: list[str]) -> str | None:
    try:
        entries = os.listdir(maps_dir)
    except OSError:
        return None
    by_lower: dict[str, str] = {}
    for entry in entries:
        full = os.path.join(maps_dir, entry)
        if os.path.isfile(full):
            by_lower.setdefault(entry.lower(), full)
    for base in candidates:
        base_l = base.lower()
        for ext in (".png", ".exr", ".tif", ".tiff", ".jpg"):
            hit = by_lower.get(base_l + ext)
            if hit is not None:
                return hit
    return None


def configure_cycles_optix(scene, samples: int, view_transform: str, exposure: float) -> str:
    scene.render.engine = "CYCLES"
    prefs = bpy.context.preferences.addons["cycles"].preferences
    backend = "CPU"
    for dt in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"):
        try:
            prefs.compute_device_type = dt
            prefs.refresh_devices()
            gpu_devs = [d for d in prefs.devices if d.type == dt]
            if gpu_devs:
                for d in prefs.devices:
                    d.use = d.type == dt
                scene.cycles.device = "GPU"
                backend = f"{dt}:{','.join(d.name for d in gpu_devs)}"
                break
        except Exception:
            pass
    if backend == "CPU":
        try:
            prefs.compute_device_type = "NONE"
        except Exception:
            pass
        scene.cycles.device = "CPU"
    print(f"[Lookdev] Cycles backend: {backend}")

    scene.cycles.samples = samples
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.012
    scene.cycles.use_denoising = True
    try:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
        scene.cycles.denoising_use_gpu = backend != "CPU"
        scene.cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"
    except Exception:
        pass
    scene.cycles.max_bounces = 8
    scene.cycles.diffuse_bounces = 4
    scene.cycles.glossy_bounces = 4
    scene.cycles.transmission_bounces = 4
    scene.cycles.transparent_max_bounces = 4

    for vt_candidate in (view_transform, "AgX", "Filmic", "Standard"):
        try:
            scene.view_settings.view_transform = vt_candidate
            break
        except Exception:
            continue
    try:
        scene.view_settings.look = "None"
    except Exception:
        pass
    scene.view_settings.exposure = exposure
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    return backend


def measure_hdri_photometry(img, hdri_path: str) -> tuple[float, float, float]:
    """Return (l_diff_horiz, peak_phi_deg, peak_elev_deg) for exact 18%-grey EV & key alignment."""
    cached = _HDRI_PHOTO_CACHE.get(hdri_path)
    if cached is not None:
        return cached
    w, hh = img.size[0], img.size[1]
    arr = np.empty(w * hh * 4, dtype=np.float32)
    img.pixels.foreach_get(arr)
    rgb = np.nan_to_num(arr.reshape(hh, w, 4)[:, :, :3], nan=0.0, posinf=0.0, neginf=0.0)
    lum = 0.2126 * rgb[:, :, 0] + 0.7152 * rgb[:, :, 1] + 0.0722 * rgb[:, :, 2]
    elev = np.linspace(-math.pi / 2, math.pi / 2, hh, dtype=np.float32)[:, None]
    upper_w = np.broadcast_to(np.maximum(0.0, np.sin(elev)) * np.cos(elev), (hh, w))
    l_diff_horiz = float(np.sum(lum * upper_w) / max(1e-6, float(np.sum(upper_w))))

    upper_lum = lum.copy()
    upper_lum[: hh // 2, :] = 0.0
    py, px = np.unravel_index(int(np.argmax(upper_lum)), upper_lum.shape)
    peak_phi_deg = float((0.5 - (px + 0.5) / w) * 360.0)
    peak_elev_deg = float(-90.0 + 180.0 * (py / max(1, hh - 1)))
    result = (max(1e-5, l_diff_horiz), peak_phi_deg, peak_elev_deg)
    _HDRI_PHOTO_CACHE[hdri_path] = result
    return result


def set_world_hdri(
    scene,
    sd_hdri_dir: str,
    hdri_name: str,
    strength: float = 1.0,
    rot_z_deg: float = 0.0,
    bg_dim: float = 0.04,
    auto_ev: bool = True,
    ev_offset: float = 0.0,
    target_key_phi_deg: float | None = None,
) -> float:
    """Configure World HDRI with optional exact 18%-grey EV normalization and key azimuth alignment."""
    world = bpy.data.worlds.new("LookdevWorld")
    scene.world = world
    if not world.node_tree:
        world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()

    n_tc = nt.nodes.new("ShaderNodeTexCoord")
    n_mp = nt.nodes.new("ShaderNodeMapping")
    n_env = nt.nodes.new("ShaderNodeTexEnvironment")

    hdri_path = hdri_name if os.path.isabs(hdri_name) else os.path.join(sd_hdri_dir, hdri_name)
    if not os.path.exists(hdri_path):
        fallback = os.path.join(sd_hdri_dir, "panorama_map.hdr")
        hdri_path = fallback if os.path.exists(fallback) else ""

    eff_strength = strength
    eff_rot_z = rot_z_deg
    if hdri_path:
        img = bpy.data.images.load(hdri_path, check_existing=True)
        n_env.image = img
        l_up, peak_phi, _peak_elev = measure_hdri_photometry(img, hdri_path)
        if auto_ev:
            eff_strength = (2.0**ev_offset) / l_up
        if target_key_phi_deg is not None:
            # Verified in Cycles: Mapping.Rotation.z = peak_phi - target_world_phi places peak at target_world_phi.
            eff_rot_z = peak_phi - target_key_phi_deg

    n_mp.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(eff_rot_z))

    n_bg_lit = nt.nodes.new("ShaderNodeBackground")
    n_bg_lit.inputs["Strength"].default_value = eff_strength
    n_bg_cam = nt.nodes.new("ShaderNodeBackground")
    n_bg_cam.inputs["Color"].default_value = (bg_dim, bg_dim, bg_dim, 1.0)
    n_bg_cam.inputs["Strength"].default_value = 1.0

    n_lp = nt.nodes.new("ShaderNodeLightPath")
    n_mix = nt.nodes.new("ShaderNodeMixShader")
    n_out = nt.nodes.new("ShaderNodeOutputWorld")

    nt.links.new(n_tc.outputs["Generated"], n_mp.inputs["Vector"])
    nt.links.new(n_mp.outputs["Vector"], n_env.inputs["Vector"])
    if hdri_path:
        nt.links.new(n_env.outputs["Color"], n_bg_lit.inputs["Color"])
    else:
        n_bg_lit.inputs["Color"].default_value = (0.5, 0.5, 0.5, 1.0)
    nt.links.new(n_lp.outputs["Is Camera Ray"], n_mix.inputs["Fac"])
    nt.links.new(n_bg_lit.outputs["Background"], n_mix.inputs[1])
    nt.links.new(n_bg_cam.outputs["Background"], n_mix.inputs[2])
    nt.links.new(n_mix.outputs["Shader"], n_out.inputs["Surface"])
    return eff_strength


def load_tex(nt, filepath: str, colorspace: str, mapping_out, loc):
    node = nt.nodes.new("ShaderNodeTexImage")
    node.location = loc
    img = bpy.data.images.load(filepath, check_existing=True)
    img.colorspace_settings.name = colorspace
    node.image = img
    nt.links.new(mapping_out, node.inputs["Vector"])
    return node


def build_pbr_material(
    name: str,
    maps_dir: str,
    uv_scale=(1.0, 1.0),
    disp_scale: float = 0.022,
    normal_format: str = "dx",
    normal_blend: float = 0.35,
    ao_strength: float = 0.18,
    roughness_offset: float = 0.0,
    use_displacement: bool = True,
):
    mat = bpy.data.materials.new(name)
    if not mat.node_tree:
        mat.use_nodes = True
    mat.displacement_method = "DISPLACEMENT" if use_displacement else "BUMP"

    nt = mat.node_tree
    nt.nodes.clear()

    n_out = nt.nodes.new("ShaderNodeOutputMaterial")
    n_out.location = (600, 0)
    n_bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    n_bsdf.location = (220, 0)
    n_bsdf.inputs["IOR"].default_value = 1.50
    nt.links.new(n_bsdf.outputs["BSDF"], n_out.inputs["Surface"])

    n_tc = nt.nodes.new("ShaderNodeTexCoord")
    n_tc.location = (-1000, 0)
    n_mp = nt.nodes.new("ShaderNodeMapping")
    n_mp.location = (-800, 0)
    n_mp.inputs["Scale"].default_value = (uv_scale[0], uv_scale[1], 1.0)
    nt.links.new(n_tc.outputs["UV"], n_mp.inputs["Vector"])
    uv_out = n_mp.outputs["Vector"]

    p_bc = find_map(maps_dir, ["basecolor", "base_color", "albedo", "diffuse"])
    p_ao = find_map(maps_dir, ["ambientocclusion", "ambient_occlusion", "ao"])
    if p_bc:
        n_bc = load_tex(nt, p_bc, "sRGB", uv_out, (-480, 320))
        if p_ao and ao_strength > 1e-4:
            n_ao = load_tex(nt, p_ao, "Non-Color", uv_out, (-480, 60))
            n_mix = nt.nodes.new("ShaderNodeMix")
            n_mix.location = (-120, 260)
            n_mix.data_type = "RGBA"
            n_mix.blend_type = "MULTIPLY"
            n_mix.inputs["Factor"].default_value = ao_strength
            nt.links.new(n_bc.outputs["Color"], n_mix.inputs[6])
            nt.links.new(n_ao.outputs["Color"], n_mix.inputs[7])
            nt.links.new(n_mix.outputs[2], n_bsdf.inputs["Base Color"])
        else:
            nt.links.new(n_bc.outputs["Color"], n_bsdf.inputs["Base Color"])

    p_mt = find_map(maps_dir, ["metallic", "metalness"])
    if p_mt:
        n_mt = load_tex(nt, p_mt, "Non-Color", uv_out, (-480, -200))
        nt.links.new(n_mt.outputs["Color"], n_bsdf.inputs["Metallic"])

    p_rg = find_map(maps_dir, ["roughness"])
    if p_rg:
        n_rg = load_tex(nt, p_rg, "Non-Color", uv_out, (-480, -440))
        if abs(roughness_offset) > 1e-4:
            n_add = nt.nodes.new("ShaderNodeMath")
            n_add.location = (-140, -440)
            n_add.operation = "ADD"
            n_add.use_clamp = True
            n_add.inputs[1].default_value = roughness_offset
            nt.links.new(n_rg.outputs["Color"], n_add.inputs[0])
            nt.links.new(n_add.outputs["Value"], n_bsdf.inputs["Roughness"])
        else:
            nt.links.new(n_rg.outputs["Color"], n_bsdf.inputs["Roughness"])

    for map_keys, socket_name, yloc in [
        (["coat", "coatweight", "clearcoat"], "Coat Weight", -1100),
        (["coatroughness", "coat_roughness"], "Coat Roughness", -1320),
        (["subsurface", "scattering", "sss"], "Subsurface Weight", -1540),
        (["anisotropy", "anisotropic"], "Anisotropic", -1760),
    ]:
        pm = find_map(maps_dir, map_keys)
        if pm and socket_name in n_bsdf.inputs:
            nm_opt = load_tex(nt, pm, "Non-Color", uv_out, (-480, yloc))
            nt.links.new(nm_opt.outputs["Color"], n_bsdf.inputs[socket_name])

    p_ht = find_map(maps_dir, ["height", "displacement", "disp"])
    actually_displacing = bool(p_ht and use_displacement and disp_scale > 0.0)

    p_nm = find_map(maps_dir, ["normal", "normal_dx", "normal_gl"])
    eff_normal = normal_blend if actually_displacing else (normal_blend if normal_blend <= 1e-4 else 1.0)
    if p_nm and eff_normal > 1e-4:
        n_nm = load_tex(nt, p_nm, "Non-Color", uv_out, (-480, -700))
        n_nmap = nt.nodes.new("ShaderNodeNormalMap")
        n_nmap.location = (20, -700)
        n_nmap.space = "TANGENT"
        n_nmap.inputs["Strength"].default_value = eff_normal
        # Respect explicit _gl filename convention even when normal_format defaults to dx
        nm_stem = os.path.splitext(os.path.basename(p_nm))[0].lower()
        needs_dx_flip = normal_format == "dx" and not nm_stem.endswith("_gl")
        if needs_dx_flip:
            n_sep = nt.nodes.new("ShaderNodeSeparateColor")
            n_sep.location = (-260, -700)
            n_inv = nt.nodes.new("ShaderNodeMath")
            n_inv.location = (-140, -730)
            n_inv.operation = "SUBTRACT"
            n_inv.inputs[0].default_value = 1.0
            n_cmb = nt.nodes.new("ShaderNodeCombineColor")
            n_cmb.location = (-60, -700)
            nt.links.new(n_nm.outputs["Color"], n_sep.inputs["Color"])
            nt.links.new(n_sep.outputs["Red"], n_cmb.inputs["Red"])
            nt.links.new(n_sep.outputs["Green"], n_inv.inputs[1])
            nt.links.new(n_inv.outputs["Value"], n_cmb.inputs["Green"])
            nt.links.new(n_sep.outputs["Blue"], n_cmb.inputs["Blue"])
            nt.links.new(n_cmb.outputs["Color"], n_nmap.inputs["Color"])
        else:
            nt.links.new(n_nm.outputs["Color"], n_nmap.inputs["Color"])
        nt.links.new(n_nmap.outputs["Normal"], n_bsdf.inputs["Normal"])

    if actually_displacing:
        n_ht = load_tex(nt, p_ht, "Non-Color", uv_out, (-480, -960))
        n_disp = nt.nodes.new("ShaderNodeDisplacement")
        n_disp.location = (220, -420)
        # WORLD space ensures exact physical meters even when imported cm-unit FBX shapes carry unapplied 0.01 object scale
        n_disp.space = "WORLD"
        n_disp.inputs["Midlevel"].default_value = 0.50
        n_disp.inputs["Scale"].default_value = disp_scale
        nt.links.new(n_ht.outputs["Color"], n_disp.inputs["Height"])
        nt.links.new(n_disp.outputs["Displacement"], n_out.inputs["Displacement"])

    return mat


def build_unlit_aov_material(
    name: str,
    maps_dir: str,
    channel: str,
    uv_scale=(1.0, 1.0),
    disp_scale: float = 0.0,
    ao_strength: float = 0.0,
    roughness_offset: float = 0.0,
):
    """Unlit Emission shader for direct BaseColor or Roughness inspection matching displaced geometry & offsets."""
    mat = bpy.data.materials.new(name)
    if not mat.node_tree:
        mat.use_nodes = True
    p_ht = find_map(maps_dir, ["height", "displacement", "disp"])
    use_disp = bool(p_ht and disp_scale > 0.0)
    mat.displacement_method = "DISPLACEMENT" if use_disp else "BUMP"
    nt = mat.node_tree
    nt.nodes.clear()

    n_out = nt.nodes.new("ShaderNodeOutputMaterial")
    n_em = nt.nodes.new("ShaderNodeEmission")
    n_em.inputs["Strength"].default_value = 1.0
    nt.links.new(n_em.outputs["Emission"], n_out.inputs["Surface"])

    n_tc = nt.nodes.new("ShaderNodeTexCoord")
    n_mp = nt.nodes.new("ShaderNodeMapping")
    n_mp.inputs["Scale"].default_value = (uv_scale[0], uv_scale[1], 1.0)
    nt.links.new(n_tc.outputs["UV"], n_mp.inputs["Vector"])
    uv_out = n_mp.outputs["Vector"]

    if channel == "basecolor":
        fp = find_map(maps_dir, ["basecolor", "base_color", "albedo", "diffuse"])
        if fp:
            n_tx = load_tex(nt, fp, "sRGB", uv_out, (-300, 120))
            p_ao = find_map(maps_dir, ["ambientocclusion", "ambient_occlusion", "ao"])
            if p_ao and ao_strength > 1e-4:
                n_ao = load_tex(nt, p_ao, "Non-Color", uv_out, (-300, -120))
                n_mix = nt.nodes.new("ShaderNodeMix")
                n_mix.data_type = "RGBA"
                n_mix.blend_type = "MULTIPLY"
                n_mix.inputs["Factor"].default_value = ao_strength
                nt.links.new(n_tx.outputs["Color"], n_mix.inputs[6])
                nt.links.new(n_ao.outputs["Color"], n_mix.inputs[7])
                nt.links.new(n_mix.outputs[2], n_em.inputs["Color"])
            else:
                nt.links.new(n_tx.outputs["Color"], n_em.inputs["Color"])
        else:
            n_em.inputs["Color"].default_value = (0.5, 0.0, 0.5, 1.0)
    else:
        fp = find_map(maps_dir, ["roughness"])
        if fp:
            n_tx = load_tex(nt, fp, "Non-Color", uv_out, (-300, 0))
            if abs(roughness_offset) > 1e-4:
                n_add = nt.nodes.new("ShaderNodeMath")
                n_add.operation = "ADD"
                n_add.use_clamp = True
                n_add.inputs[1].default_value = roughness_offset
                nt.links.new(n_tx.outputs["Color"], n_add.inputs[0])
                nt.links.new(n_add.outputs["Value"], n_em.inputs["Color"])
            else:
                nt.links.new(n_tx.outputs["Color"], n_em.inputs["Color"])
        else:
            n_em.inputs["Color"].default_value = (0.5, 0.0, 0.5, 1.0)

    if use_disp:
        n_ht = load_tex(nt, p_ht, "Non-Color", uv_out, (-300, -320))
        n_disp = nt.nodes.new("ShaderNodeDisplacement")
        n_disp.space = "WORLD"
        n_disp.inputs["Midlevel"].default_value = 0.50
        n_disp.inputs["Scale"].default_value = disp_scale
        nt.links.new(n_ht.outputs["Color"], n_disp.inputs["Height"])
        nt.links.new(n_disp.outputs["Displacement"], n_out.inputs["Displacement"])
    return mat


def add_adaptive_subsurf(obj, pixel_size: float = 0.85, base_levels: int = 1):
    for p in obj.data.polygons:
        p.use_smooth = True
    mod = obj.modifiers.new("AdaptiveSubdiv", "SUBSURF")
    mod.subdivision_type = "CATMULL_CLARK"
    mod.levels = base_levels
    mod.render_levels = 5
    # Blender 5.0+ moved adaptive subdivision onto the Subsurf modifier; Blender 4.5 uses obj.cycles + EXPERIMENTAL
    if hasattr(mod, "use_adaptive_subdivision"):
        mod.use_adaptive_subdivision = True
        if hasattr(mod, "adaptive_pixel_size"):
            mod.adaptive_pixel_size = pixel_size
    else:
        try:
            bpy.context.scene.cycles.feature_set = "EXPERIMENTAL"
            if hasattr(obj, "cycles") and hasattr(obj.cycles, "use_adaptive_subdivision"):
                obj.cycles.use_adaptive_subdivision = True
                if hasattr(obj.cycles, "dicing_rate"):
                    obj.cycles.dicing_rate = pixel_size
        except Exception:
            mod.render_levels = 4


def add_studio_floor(z_min: float = 0.0):
    bpy.ops.mesh.primitive_plane_add(size=18.0, location=(0.0, 0.0, z_min - 0.002))
    fl = bpy.context.active_object
    fl.name = "StudioFloor"
    fl.is_shadow_catcher = True
    # Neutral dark matte charcoal material prevents Blender's default 0.8-white diffuse floor from blasting white
    # bounce light into chrome ref balls and dark-leather undersides!
    mat = bpy.data.materials.new("StudioFloor_Mat")
    if not mat.node_tree:
        mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (0.042, 0.042, 0.042, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.94
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.02
    fl.data.materials.append(mat)
    return fl


def add_negative_fill_flag(
    name: str,
    location: tuple[float, float, float],
    target: tuple[float, float, float],
    size: tuple[float, float] = (1.8, 1.4),
):
    """Off-camera matte black studio flag (camera & shadow invisible) for controlled dark-edge contrast."""
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=location)
    flag = bpy.context.active_object
    flag.name = name
    flag.scale = (size[0], size[1], 1.0)
    direction = mathutils.Vector(target) - flag.location
    flag.rotation_euler = direction.to_track_quat("Z", "Y").to_euler()
    flag.visible_camera = False
    # Never cast giant flag shadow across StudioFloor shadow-catcher (prevents harsh black floor band / horizon seam!)
    flag.visible_shadow = False
    mat = bpy.data.materials.new(name + "_Mat")
    if not mat.node_tree:
        mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (0.008, 0.008, 0.008, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.96
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.02
    flag.data.materials.append(mat)
    return flag


def add_lookdev_ref_balls(
    grey_loc=(-0.66, -0.34, 0.105),
    chrome_loc=(-0.40, -0.49, 0.105),
    radius: float = 0.105,
    include_grayscale_ramp: bool = False,
):
    specs = [
        ("Ref_Grey18", grey_loc, (0.18, 0.18, 0.18, 1.0), 0.0, 0.65, 0.15),
        ("Ref_Chrome", chrome_loc, (0.94, 0.94, 0.94, 1.0), 1.0, 0.012, 0.50),
    ]
    for name, loc, col, met, rgh, spec in specs:
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=24, radius=radius, location=loc)
        sp = bpy.context.active_object
        sp.name = name
        # Keep calibration spheres visible in camera & casting grounded contact shadows, but disable indirect
        # diffuse/glossy bounce onto hero geometry (prevents chrome-ball bright bounce blobs on dark shadow sides!)
        sp.visible_diffuse = False
        sp.visible_glossy = False
        for p in sp.data.polygons:
            p.use_smooth = True
        mat = bpy.data.materials.new(name + "_Mat")
        if not mat.node_tree:
            mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        bsdf.inputs["Base Color"].default_value = col
        bsdf.inputs["Metallic"].default_value = met
        bsdf.inputs["Roughness"].default_value = rgh
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = spec
        sp.data.materials.append(mat)

    if include_grayscale_ramp:
        # 6-patch neutral grayscale reference strip (linear 3.1% .. 90%) cleanly framed in front of ref balls
        patches = (0.031, 0.090, 0.180, 0.362, 0.591, 0.900)
        base_x, base_y, base_z = grey_loc[0] + 0.18, grey_loc[1] - 0.54, 0.030
        for idx, val in enumerate(patches):
            px = base_x + idx * 0.048
            py = base_y + idx * 0.020
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(px, py, base_z))
            chip = bpy.context.active_object
            chip.name = f"Ref_GrayPatch_{idx}"
            chip.visible_diffuse = False
            chip.visible_glossy = False
            chip.scale = (0.042, 0.010, 0.048)
            # Face camera at (+1.10, -2.35, +1.18): yaw +25 deg, tilt -26 deg upward so dark #1 patch catches studio key cleanly
            chip.rotation_euler = (math.radians(-26.0), 0.0, math.radians(25.0))
            mat = bpy.data.materials.new(chip.name + "_Mat")
            if not mat.node_tree:
                mat.use_nodes = True
            bsdf = mat.node_tree.nodes.get("Principled BSDF")
            bsdf.inputs["Base Color"].default_value = (val, val, val, 1.0)
            bsdf.inputs["Roughness"].default_value = 0.92
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.02
            chip.data.materials.append(mat)


def add_directional_light(scene, name, ltype, location, target, energy, size_or_angle, color=(1.0, 0.99, 0.97)):
    ld = bpy.data.lights.new(name, type=ltype)
    ld.energy = energy
    ld.color = color
    if ltype == "SUN":
        ld.angle = math.radians(size_or_angle)
    elif ltype == "AREA":
        ld.shape = "RECTANGLE"
        ld.size = size_or_angle[0]
        ld.size_y = size_or_angle[1]
    lo = bpy.data.objects.new(name, ld)
    scene.collection.objects.link(lo)
    lo.location = mathutils.Vector(location)
    direction = mathutils.Vector(target) - lo.location
    lo.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return lo


def setup_camera(
    scene,
    location,
    target,
    lens: float = 65.0,
    res_x: int = 1024,
    res_y: int = 1024,
    ortho_scale: float | None = None,
):
    cam_data = bpy.data.cameras.new("LookdevCam")
    if ortho_scale is not None:
        cam_data.type = "ORTHO"
        cam_data.ortho_scale = ortho_scale
    else:
        cam_data.type = "PERSP"
        cam_data.lens = lens
    cam_data.clip_start = 0.005
    cam_data.clip_end = 100.0
    cam_obj = bpy.data.objects.new("LookdevCam", cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = mathutils.Vector(location)
    direction = mathutils.Vector(target) - cam_obj.location
    if abs(direction.x) < 1e-6 and abs(direction.y) < 1e-6:
        # Exact top-down nadir view: avoid gimbal ambiguity with track_quat
        cam_obj.rotation_euler = (0.0, 0.0, 0.0)
    else:
        cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam_obj
    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y
    scene.render.resolution_percentage = 100
    return cam_obj


def clear_scene_keep_images(scene):
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for m in list(bpy.data.meshes):
        bpy.data.meshes.remove(m, do_unlink=True)
    for light in list(bpy.data.lights):
        bpy.data.lights.remove(light, do_unlink=True)
    for c in list(bpy.data.cameras):
        bpy.data.cameras.remove(c, do_unlink=True)
    for mat in list(bpy.data.materials):
        bpy.data.materials.remove(mat, do_unlink=True)
    for w in list(bpy.data.worlds):
        bpy.data.worlds.remove(w, do_unlink=True)
    scene.camera = None


def import_sd_shape(sd_shapes_dir: str, fbx_name: str):
    fp = os.path.join(sd_shapes_dir, fbx_name)
    if os.path.exists(fp):
        before = set(bpy.context.scene.objects)
        bpy.ops.import_scene.fbx(filepath=fp)
        # Only return newly imported FBX meshes so pre-existing negative-fill flags are NEVER overwritten!
        meshes = [o for o in bpy.context.scene.objects if o not in before and o.type == "MESH"]
        # Bake FBX centimeter scale (0.01) directly into mesh transforms so Adaptive Subdivision & displacement stay 1:1
        bpy.ops.object.select_all(action="DESELECT")
        for o in meshes:
            o.select_set(True)
        if meshes:
            bpy.context.view_layer.objects.active = meshes[0]
            bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        return meshes
    bpy.ops.mesh.primitive_uv_sphere_add(segments=64, ring_count=32, radius=0.48, location=(0.0, 0.0, 0.48))
    return [bpy.context.active_object]


def render_shot(scene, out_path: str):
    scene.render.filepath = out_path
    t0 = time.perf_counter()
    bpy.ops.render.render(write_still=True)
    dt = time.perf_counter() - t0
    print(
        f"[Lookdev] Rendered {os.path.basename(out_path)} ({scene.render.resolution_x}x{scene.render.resolution_y}) in {dt:.2f}s"
    )


# =============================================================================
# ZERO-DEPENDENCY 5x7 BITMAP HUD FONT & EXTERNAL-CAPTION PNG COMPOSER
# =============================================================================
_FONT_5X7: dict[str, tuple[str, ...]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11100", "10010", "10001", "10001", "10001", "10010", "11100"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01110"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "00010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00001", "01110"),
    ":": ("00000", "00100", "00100", "00000", "00100", "00100", "00000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    "=": ("00000", "00000", "11111", "00000", "11111", "00000", "00000"),
    "/": ("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "|": ("00100", "00100", "00100", "00100", "00100", "00100", "00100"),
    "%": ("11001", "11010", "00010", "00100", "01000", "01011", "10011"),
    "(": ("00010", "00100", "01000", "01000", "01000", "00100", "00010"),
    ")": ("01000", "00100", "00010", "00010", "00010", "00100", "01000"),
    "[": ("01110", "01000", "01000", "01000", "01000", "01000", "01110"),
    "]": ("01110", "00010", "00010", "00010", "00010", "00010", "01110"),
    "&": ("01100", "10010", "10100", "01000", "10101", "10010", "01101"),
    ">": ("10000", "01000", "00100", "00010", "00100", "01000", "10000"),
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
}


def _draw_text(
    canvas: np.ndarray,
    text: str,
    x: int,
    y: int,
    scale: int = 2,
    color=(232, 236, 240),
    max_x: int | None = None,
) -> None:
    ch, cw = canvas.shape[:2]
    x_lim = cw if max_x is None else min(cw, max_x)
    cx = x
    for char in text.upper():
        if cx + 5 * scale > x_lim:
            break
        glyph = _FONT_5X7.get(char, _FONT_5X7[" "])
        for row_i, row in enumerate(glyph):
            py0 = y + row_i * scale
            if py0 >= ch or py0 + scale <= 0:
                continue
            for col_i, bit in enumerate(row):
                if bit == "1":
                    px0 = cx + col_i * scale
                    if 0 <= px0 and px0 + scale <= x_lim:
                        canvas[max(0, py0) : min(ch, py0 + scale), px0 : px0 + scale] = color
        cx += 6 * scale


def _load_rgb_u8(path: str) -> np.ndarray:
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size[0], img.size[1]
        arr = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(arr)
        rgb = arr.reshape(h, w, 4)[::-1, :, :3]
        return np.clip(np.round(rgb * 255.0), 0, 255).astype(np.uint8)
    finally:
        bpy.data.images.remove(img)


def _resize_rgb(arr: np.ndarray, tw: int, th: int) -> np.ndarray:
    sh, sw = arr.shape[:2]
    if (sw, sh) == (tw, th):
        return arr.copy()
    ys = np.linspace(0, sh - 1, th, dtype=np.float32)
    xs = np.linspace(0, sw - 1, tw, dtype=np.float32)
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    y1 = np.minimum(y0 + 1, sh - 1)
    x1 = np.minimum(x0 + 1, sw - 1)
    wy = (ys - y0)[:, None, None]
    wx = (xs - x0)[None, :, None]
    top = arr[y0][:, x0] * (1.0 - wx) + arr[y0][:, x1] * wx
    bot = arr[y1][:, x0] * (1.0 - wx) + arr[y1][:, x1] * wx
    out = top * (1.0 - wy) + bot * wy
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def _fit_letterbox_rgb(arr: np.ndarray, tw: int, th: int, bg=(18, 18, 22)) -> np.ndarray:
    """Aspect-preserving fit (no destructive cropping on wide silhouette/macro shots)."""
    ih, iw = arr.shape[:2]
    scale = min(tw / max(1, iw), th / max(1, ih))
    nw = max(1, int(round(iw * scale)))
    nh = max(1, int(round(ih * scale)))
    resized = _resize_rgb(arr, nw, nh)
    out = np.full((th, tw, 3), bg, dtype=np.uint8)
    y0 = (th - nh) // 2
    x0 = (tw - nw) // 2
    out[y0 : y0 + nh, x0 : x0 + nw] = resized
    return out


def _write_png_rgb(path: str, rgb: np.ndarray) -> None:
    h, w = rgb.shape[:2]
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as handle:
        handle.write(png)


def _compose_2x2_labeled(
    out_path: str,
    tile_specs: list[tuple[str, str]],
    header_text: str,
) -> bool:
    if not all(os.path.exists(fp) for fp, _ in tile_specs):
        return False
    tiles = [_load_rgb_u8(fp) for fp, _ in tile_specs]
    th, tw = tiles[0].shape[:2]
    hdr_h = 38
    cap_h = 26
    pad = 4
    cell_h = th + cap_h
    total_w = tw * 2 + pad
    total_h = hdr_h + cell_h * 2 + pad
    grid = np.full((total_h, total_w, 3), 18, dtype=np.uint8)
    grid[0:hdr_h, :] = (24, 26, 32)
    hdr_scale = 2 if total_w >= 860 else 1
    cap_scale = 2 if tw >= 460 else 1
    _draw_text(
        grid, header_text, 12, 12 if hdr_scale == 2 else 15, scale=hdr_scale, color=(235, 210, 155), max_x=total_w - 8
    )
    for idx, (tile, (_fp, label)) in enumerate(zip(tiles, tile_specs)):
        r, c = divmod(idx, 2)
        y0 = hdr_h + r * (cell_h + pad)
        x0 = c * (tw + pad)
        grid[y0 : y0 + th, x0 : x0 + tw] = tile
        grid[y0 + th : y0 + cell_h, x0 : x0 + tw] = (24, 26, 32)
        _draw_text(
            grid,
            label,
            x0 + 10,
            y0 + th + (6 if cap_scale == 2 else 9),
            scale=cap_scale,
            color=(224, 228, 236),
            max_x=x0 + tw - 6,
        )
    _write_png_rgb(out_path, grid)
    for fp, _ in tile_specs:
        os.remove(fp)
    return True


def _ev_tag(ev: float) -> str:
    return "EV0" if abs(ev) < 1e-3 else f"EV{ev:+.2f}"


def compose_grids(out_dir: str, args, backend_label: str) -> None:
    p_nm = find_map(args.maps_dir, ["normal", "normal_dx", "normal_gl"])
    p_ht = find_map(args.maps_dir, ["height", "displacement", "disp"])
    p_bc = find_map(args.maps_dir, ["basecolor", "base_color", "albedo", "diffuse"])
    p_rg = find_map(args.maps_dir, ["roughness"])
    nm_stem = os.path.splitext(os.path.basename(p_nm))[0].lower() if p_nm else ""
    actual_dx_flip = args.normal_format == "dx" and not nm_stem.endswith("_gl")
    norm_tag = "DX->GL" if actual_dx_flip else "GL"
    actually_displacing = bool(p_ht and args.disp_scale > 0.0)
    eff_norm = args.normal_blend if actually_displacing else (args.normal_blend if args.normal_blend <= 1e-4 else 1.0)
    ev_main = _ev_tag(args.exposure)
    ev_sil = _ev_tag(args.exposure - 1.85)
    ev_rim = _ev_tag(args.exposure + 0.60)
    disp_lbl = f"DISP {args.disp_scale * 1000.0:.1f}MM/1M" if actually_displacing else "DISP OFF"

    # 1. Compose 2x2 multi-HDRI calibration matrix with transparent per-quadrant exposure tags
    hdri_specs = [
        (os.path.join(out_dir, "_hdri_tomoco.png"), f"TL: TOMOCO STUDIO [AUTO {ev_main}]"),
        (os.path.join(out_dir, "_hdri_daylight.png"), f"TR: ATELIER DAYLIGHT [AUTO {ev_main}]"),
        (os.path.join(out_dir, "_hdri_hardsun.png"), f"BL: HARD SUN OUTDOOR [6:1 SUN {ev_main}]"),
        (os.path.join(out_dir, "_hdri_darkrim.png"), f"BR: BLACK RIM STUDIO [{ev_rim}]"),
    ]
    if _compose_2x2_labeled(
        os.path.join(out_dir, "05_grazing_hdri_compare.png"),
        hdri_specs,
        f"4-HDRI GRAZING CALIBRATION | {args.view_transform} | 18% GREY REFERENCE",
    ):
        print("[Lookdev] Saved EV-locked 2x2 multi-HDRI matrix: 05_grazing_hdri_compare.png")

    # 2. Compose 2x2 AOV & Disp-vs-Normal diagnostic matrix with live numeric stats + 0..1 linear bar
    bc_fp = os.path.join(out_dir, "_diag_basecolor.png")
    rg_fp = os.path.join(out_dir, "_diag_roughness.png")
    bc_lbl = "BL: UNLIT BASECOLOR (SRGB)"
    rg_lbl = "BR: UNLIT ROUGHNESS (RAW 0-1)"
    if os.path.exists(bc_fp):
        if p_bc is None:
            bc_lbl = "BL: BASECOLOR [MISSING]"
        else:
            bc_u8 = _load_rgb_u8(bc_fp)
            bc_l = 0.2126 * bc_u8[:, :, 0] + 0.7152 * bc_u8[:, :, 1] + 0.0722 * bc_u8[:, :, 2]
            bc_lbl = (
                f"BL: BASECOLOR SRGB {int(round(float(np.percentile(bc_l, 2))))}-"
                f"{int(round(float(bc_l.mean())))}-{int(round(float(np.percentile(bc_l, 98))))}/255"
            )
    if os.path.exists(rg_fp):
        if p_rg is None:
            rg_lbl = "BR: ROUGHNESS [MISSING]"
        else:
            rg_u8 = _load_rgb_u8(rg_fp)
            rg_f = rg_u8.mean(axis=2) / 255.0
            rg_lbl = (
                f"BR: ROUGH RAW {float(np.percentile(rg_f, 2)):.2f}/"
                f"{float(rg_f.mean()):.2f}/{float(np.percentile(rg_f, 98)):.2f}"
            )
            # Paint compact 11-step 0.0..1.0 linear reference scale bar + 0.0 / 0.5 / 1.0 labels along bottom of Roughness AOV tile
            rh, rw = rg_u8.shape[:2]
            bar_h = 14
            bar_w = min(220, rw - 20)
            x0 = rw - bar_w - 8
            y0 = rh - bar_h - 6
            rg_u8[y0 - 14 : y0 + bar_h + 2, x0 - 2 : x0 + bar_w + 2] = (16, 16, 20)
            _draw_text(rg_u8, "0.0", x0, y0 - 11, scale=1, color=(215, 220, 228))
            _draw_text(rg_u8, "0.5", x0 + bar_w // 2 - 9, y0 - 11, scale=1, color=(215, 220, 228))
            _draw_text(rg_u8, "1.0", x0 + bar_w - 17, y0 - 11, scale=1, color=(215, 220, 228))
            for step in range(11):
                sx0 = x0 + int(step * bar_w / 11)
                sx1 = x0 + int((step + 1) * bar_w / 11)
                val = int(round(step * 25.5))
                rg_u8[y0 : y0 + bar_h, sx0:sx1] = (val, val, val)
            _write_png_rgb(rg_fp, rg_u8)

    diag_specs = [
        (
            os.path.join(out_dir, "_diag_disp_only.png"),
            "TL: DISP ONLY (NORMAL=0.00)" if actually_displacing else "TL: BASE SHADING (NORMAL=0.00)",
        ),
        (
            os.path.join(out_dir, "_diag_disp_normal.png"),
            f"TR: {'DISP + ' if actually_displacing else ''}NORMAL ({eff_norm:.2f} {norm_tag})",
        ),
        (bc_fp, bc_lbl),
        (rg_fp, rg_lbl),
    ]
    if _compose_2x2_labeled(
        os.path.join(out_dir, "08_diag_disp_vs_normal_aov.png"),
        diag_specs,
        f"PBR AOV & DOUBLE-DIPPING AUDIT | {disp_lbl} | NORM {eff_norm:.2f}",
    ):
        print("[Lookdev] Saved 2x2 AOV diagnostic strip: 08_diag_disp_vs_normal_aov.png")

    # 2b. Add clean diagnostic bottom HUD strip to standalone 07_silhouette_8deg_disp.png (keep _sil_raw for Contact Sheet to avoid duplicate HUD!)
    sil_raw = os.path.join(out_dir, "_sil_raw.png")
    if os.path.exists(sil_raw):
        sil_img = _load_rgb_u8(sil_raw)
        sh, sw = sil_img.shape[:2]
        cap_h = 28
        out_sil = np.full((sh + cap_h, sw, 3), 24, dtype=np.uint8)
        out_sil[0:sh, :] = sil_img
        out_sil[sh : sh + cap_h, :] = (24, 26, 32)
        sil_relief = "TRUE GEOMETRY RELIEF" if actually_displacing else "BUMP ONLY"
        sil_txt = f"07 SILHOUETTE 8DEG BACKLIT [{ev_sil}] | {disp_lbl} | {sil_relief}"
        sil_scale = 2 if (len(sil_txt) * 12 + 24) <= sw else 1
        _draw_text(
            out_sil,
            sil_txt,
            12,
            sh + (7 if sil_scale == 2 else 10),
            scale=sil_scale,
            color=(235, 210, 155),
            max_x=sw - 8,
        )
        _write_png_rgb(os.path.join(out_dir, "07_silhouette_8deg_disp.png"), out_sil)

    # 3. Compose studio contact sheet: ordered 01|02|03 over 04|06|07 with zero duplicate HUD bars (even on partial reruns!)
    sil_tile_fn = "_sil_raw.png" if os.path.exists(sil_raw) else "07_silhouette_8deg_disp.png"
    macro_mode = "TRUE-DISP" if actually_displacing else "NORMAL-ONLY"
    sheet_candidates = [
        ("01_sd_matball_tomoco.png", f"01 MATBALL + 6-STEP GREY [{ev_main}]"),
        ("02_sd_cylinder_camera_wrap.png", f"02 CYLINDER 1:1 UV + STRIP [{ev_main}]"),
        ("03_sd_cloth_drape.png", f"03 CLOTH DRAPE + REFS [{ev_main}]"),
        ("04_macro_logo_true_disp.png", f"04 MACRO 35DEG {macro_mode} [STUDIO03]"),
        ("06_topdown_4x4_tiling.png", f"06 TOPDOWN ORTHO {args.top_tile_repeat:.1f}X [20DEG SUN]"),
        (sil_tile_fn, f"07 SILHOUETTE 8DEG BACKLIT [{ev_sil}]"),
    ]
    avail = [
        (os.path.join(out_dir, fn), cap) for fn, cap in sheet_candidates if os.path.exists(os.path.join(out_dir, fn))
    ]
    if len(avail) >= 2:
        companions = []
        if os.path.exists(os.path.join(out_dir, "05_grazing_hdri_compare.png")):
            companions.append("05")
        if os.path.exists(os.path.join(out_dir, "08_diag_disp_vs_normal_aov.png")):
            companions.append("08")
        see_tag = f" (SEE {' & '.join(companions)})" if companions else ""
        hud = (
            f"{len(avail)}-VIEW SHEET{see_tag} | CYCLES {backend_label} | {args.view_transform} | "
            f"{disp_lbl} | NORM {eff_norm:.2f} ({norm_tag}) | SPP {args.samples}"
        )
        cols = 3 if len(avail) >= 5 else 2
        rows = (len(avail) + cols - 1) // cols
        tw, th = 640, 580
        hdr_h = 44
        cap_h = 28
        pad = 6
        cell_h = th + cap_h
        total_w = cols * tw + (cols - 1) * pad
        total_h = hdr_h + rows * cell_h + (rows - 1) * pad
        sheet = np.full((total_h, total_w, 3), 16, dtype=np.uint8)
        sheet[0:hdr_h, :] = (24, 26, 32)
        hud_scale = 2 if (len(hud) * 12 + 28) <= total_w else 1
        _draw_text(
            sheet,
            hud,
            14,
            15 if hud_scale == 2 else 18,
            scale=hud_scale,
            color=(235, 210, 155),
            max_x=total_w - 10,
        )
        for idx, (fp, cap) in enumerate(avail):
            raw_tile = _load_rgb_u8(fp)
            # Strip baked 28px HUD bar if loading standalone 07 on a partial rerun without silhouette
            if os.path.basename(fp) == "07_silhouette_8deg_disp.png":
                rh, rw = raw_tile.shape[:2]
                if rh > int(round(rw * 9.0 / 16.0)) + 16:
                    raw_tile = raw_tile[:-28, :]
            tile = _fit_letterbox_rgb(raw_tile, tw, th, bg=(14, 15, 18))
            cx = (idx % cols) * (tw + pad)
            cy = hdr_h + (idx // cols) * (cell_h + pad)
            sheet[cy : cy + th, cx : cx + tw] = tile
            sheet[cy + th : cy + cell_h, cx : cx + tw] = (24, 26, 32)
            cap_scale = 2 if (len(cap) * 12 + 20) <= tw else 1
            _draw_text(
                sheet,
                cap,
                cx + 10,
                cy + th + (7 if cap_scale == 2 else 10),
                scale=cap_scale,
                color=(224, 228, 236),
                max_x=cx + tw - 8,
            )
        _write_png_rgb(os.path.join(out_dir, "lookdev_contact_sheet.png"), sheet)
        print(f"[Lookdev] Saved {cols}x{rows} HUD contact sheet: lookdev_contact_sheet.png")
    if os.path.exists(sil_raw):
        os.remove(sil_raw)


def run_lookdev(args):
    want = validate_args(args)
    os.makedirs(args.out_dir, exist_ok=True)
    sd_hdri_dir = os.path.join(args.sd_view3d_dir, "maps")
    sd_shapes_dir = os.path.join(args.sd_view3d_dir, "shapes")
    R = args.res

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    backend_full = configure_cycles_optix(scene, args.samples, args.view_transform, args.exposure)
    backend_short = backend_full.split(":")[0]

    if "matball" in want:
        clear_scene_keep_images(scene)
        scene.view_settings.exposure = args.exposure
        # Front-3/4 key (-60 deg) + balanced soft front fill so Mat Ball front disc is clearly legible
        set_world_hdri(
            scene,
            sd_hdri_dir,
            "tomoco_studio.exr",
            bg_dim=0.045,
            auto_ev=True,
            ev_offset=0.0,
            target_key_phi_deg=-60.0,
        )
        add_directional_light(
            scene,
            "MatBall_SoftFrontKey",
            "AREA",
            location=(1.25, -1.85, 1.45),
            target=(0.0, 0.0, 0.48),
            energy=18.0,
            size_or_angle=(1.5, 1.5),
        )
        # Raking studio softbox strip across Mat Ball front disc & rim for crisp dark-leather micro-grain sparkle
        add_directional_light(
            scene,
            "MatBall_RakingStrip",
            "AREA",
            location=(-1.40, -1.25, 1.28),
            target=(0.0, 0.0, 0.48),
            energy=34.0,
            size_or_angle=(0.35, 1.85),
        )
        meshes = import_sd_shape(sd_shapes_dir, "Mat Ball.FBX")
        # Mat Ball has 2.456 m/UV (vs 1.0 m/UV on Cylinder/Cloth) -> scale UV proportionally for 1:1 physical density
        mu, mv = _SD_MESH_UV_SCALE["Mat Ball.FBX"]
        uv_u = args.uv_wrap * mu
        uv_v = args.uv_wrap * mv
        mat = build_pbr_material(
            "SD_MatBall_Mat",
            args.maps_dir,
            uv_scale=(uv_u, uv_v),
            disp_scale=args.disp_scale / max(1e-4, args.uv_wrap),
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        for o in meshes:
            o.data.materials.clear()
            o.data.materials.append(mat)
            add_adaptive_subsurf(o, pixel_size=0.60, base_levels=1)
        add_lookdev_ref_balls(
            grey_loc=(-0.62, -0.30, 0.095), chrome_loc=(-0.38, -0.44, 0.095), radius=0.095, include_grayscale_ramp=True
        )
        add_studio_floor(0.0)
        setup_camera(scene, location=(1.10, -2.35, 1.18), target=(-0.12, -0.06, 0.42), lens=54.0, res_x=R, res_y=R)
        render_shot(scene, os.path.join(args.out_dir, "01_sd_matball_tomoco.png"))

    if "cylinder" in want:
        clear_scene_keep_images(scene)
        scene.view_settings.exposure = args.exposure
        # High-DR studio_03.exr (DR=307x, dark floor L_dn=0.078) EV-locked + off-camera negative-fill flag
        set_world_hdri(
            scene,
            sd_hdri_dir,
            "studio_03.exr",
            bg_dim=0.035,
            auto_ev=True,
            ev_offset=0.0,
            target_key_phi_deg=-35.0,
        )
        add_negative_fill_flag("Cyl_NegFill_L", location=(-1.45, -0.45, 0.60), target=(0.0, 0.0, 0.50), size=(2.0, 1.8))
        # Vertical studio softbox strip grazing across cylinder curvature -> crisp product-ad specular sweep top-to-bottom
        add_directional_light(
            scene,
            "Cyl_RakingStrip",
            "AREA",
            location=(1.35, -1.25, 0.78),
            target=(0.0, 0.0, 0.44),
            energy=34.0,
            size_or_angle=(0.30, 1.65),
        )
        meshes = import_sd_shape(sd_shapes_dir, "Rounded Cylinder.fbx")
        cu, cv = _SD_MESH_UV_SCALE["Rounded Cylinder.fbx"]
        # Exact 1.000:1.000 isotropic UV aspect ratio (eliminates horizontal logo squash)
        mat = build_pbr_material(
            "SD_Cyl_Mat",
            args.maps_dir,
            uv_scale=(args.uv_wrap * cu, args.uv_wrap * cv),
            disp_scale=args.disp_scale / max(1e-4, args.uv_wrap),
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        for o in meshes:
            o.data.materials.clear()
            o.data.materials.append(mat)
            add_adaptive_subsurf(o, pixel_size=0.55, base_levels=2)
        add_lookdev_ref_balls(grey_loc=(-0.54, -0.34, 0.078), chrome_loc=(-0.37, -0.44, 0.078), radius=0.078)
        add_studio_floor(0.0)
        setup_camera(scene, location=(0.56, -2.14, 0.78), target=(-0.12, 0.0, 0.44), lens=54.0, res_x=R, res_y=R)
        render_shot(scene, os.path.join(args.out_dir, "02_sd_cylinder_camera_wrap.png"))

    if "cloth" in want:
        clear_scene_keep_images(scene)
        scene.view_settings.exposure = args.exposure
        set_world_hdri(
            scene,
            sd_hdri_dir,
            "studio_white_umbrella_soft_light.exr",
            bg_dim=0.045,
            auto_ev=True,
            ev_offset=0.0,
            target_key_phi_deg=-40.0,
        )
        add_negative_fill_flag(
            "Cloth_NegFill_L", location=(-1.55, -0.35, 0.70), target=(0.0, 0.0, 0.40), size=(2.0, 1.8)
        )
        meshes = import_sd_shape(sd_shapes_dir, "Cloth.fbx")
        clu, clv = _SD_MESH_UV_SCALE["Cloth.fbx"]
        mat = build_pbr_material(
            "SD_Cloth_Mat",
            args.maps_dir,
            uv_scale=(args.uv_wrap * clu, args.uv_wrap * clv),
            disp_scale=args.disp_scale / max(1e-4, args.uv_wrap),
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        for o in meshes:
            o.data.materials.clear()
            o.data.materials.append(mat)
            add_adaptive_subsurf(o, pixel_size=0.70, base_levels=0)
        add_lookdev_ref_balls(grey_loc=(-0.47, -0.36, 0.064), chrome_loc=(-0.32, -0.44, 0.064), radius=0.064)
        add_studio_floor(-0.004)
        setup_camera(scene, location=(0.62, -1.86, 0.96), target=(-0.05, 0.04, 0.36), lens=58.0, res_x=R, res_y=R)
        render_shot(scene, os.path.join(args.out_dir, "03_sd_cloth_drape.png"))

    if "macro" in want:
        clear_scene_keep_images(scene)
        scene.view_settings.exposure = args.exposure
        set_world_hdri(
            scene,
            sd_hdri_dir,
            "studio_03.exr",
            bg_dim=0.04,
            auto_ev=True,
            ev_offset=0.0,
            target_key_phi_deg=68.0,
        )
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=64, y_subdivisions=64, size=1.0, location=(0.0, 0.0, 0.0))
        plane = bpy.context.active_object
        mat = build_pbr_material(
            "Macro_TrueDisp_Mat",
            args.maps_dir,
            uv_scale=(1.0, 1.0),
            disp_scale=args.disp_scale,
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        plane.data.materials.append(mat)
        add_adaptive_subsurf(plane, pixel_size=0.60, base_levels=1)
        setup_camera(
            scene,
            location=(0.02, -0.49, 0.41),
            target=(0.02, 0.125, 0.004),
            lens=72.0,
            res_x=int(R * 1.25),
            res_y=int(R * 0.9375),
        )
        render_shot(scene, os.path.join(args.out_dir, "04_macro_logo_true_disp.png"))

    if "hdri_cmp" in want:
        clear_scene_keep_images(scene)
        scene.view_settings.exposure = args.exposure
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=48, y_subdivisions=48, size=1.0, location=(0.0, 0.0, 0.0))
        plane = bpy.context.active_object
        mat = build_pbr_material(
            "HDRI_Cmp_Mat",
            args.maps_dir,
            uv_scale=(1.5, 1.5),
            disp_scale=args.disp_scale / 1.5,
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        plane.data.materials.append(mat)
        add_adaptive_subsurf(plane, pixel_size=0.80, base_levels=1)
        # Compact 18% grey + chrome calibration pill cleanly clearing max positive displacement above plane
        ref_z = 0.015 + max(0.004, 0.5 * args.disp_scale / 1.5 + 0.002)
        add_lookdev_ref_balls(grey_loc=(-0.088, -0.125, ref_z), chrome_loc=(-0.052, -0.125, ref_z), radius=0.015)
        setup_camera(
            scene,
            location=(0.0, -0.58, 0.27),
            target=(0.0, 0.06, 0.0),
            lens=75.0,
            res_x=int(R * 0.625),
            res_y=int(R * 0.46875),
        )
        # BL pairs cool sky dome (-2.15 EV) with crisp physical 0.53-deg solar disc placed in the camera's grazing
        # specular reflection quadrant (+Y side-backlit at ~22 deg elev) -> true 6:1 warm-sun vs cool-sky contrast & razor cast shadow!
        for out_fn, h_name, key_phi, ev_off, add_sun in [
            ("_hdri_tomoco.png", "tomoco_studio.exr", 64.0, 0.0, False),
            ("_hdri_daylight.png", "interior_atelier_soft_daylight.exr", 122.0, 0.0, False),
            ("_hdri_hardsun.png", "corsica_beach.exr", 52.0, -2.15, True),
            ("_hdri_darkrim.png", "studio_black_soft_light.exr", 46.0, 0.60, False),
        ]:
            set_world_hdri(
                scene,
                sd_hdri_dir,
                h_name,
                bg_dim=0.04,
                auto_ev=True,
                ev_offset=ev_off,
                target_key_phi_deg=key_phi,
            )
            sun_obj = None
            if add_sun:
                sun_obj = add_directional_light(
                    scene,
                    "Outdoor_HardSun",
                    "SUN",
                    location=(0.38, 1.35, 0.56),
                    target=(0.0, 0.0, 0.0),
                    energy=7.6,
                    size_or_angle=0.53,
                    color=(1.0, 0.95, 0.87),
                )
            render_shot(scene, os.path.join(args.out_dir, out_fn))
            if sun_obj is not None:
                bpy.data.objects.remove(sun_obj, do_unlink=True)

    if "top_tile" in want:
        clear_scene_keep_images(scene)
        scene.view_settings.exposure = args.exposure + 0.85
        set_world_hdri(
            scene,
            sd_hdri_dir,
            "tomoco_studio.exr",
            bg_dim=0.04,
            auto_ev=True,
            ev_offset=-1.65,
            target_key_phi_deg=45.0,
        )
        # Low 20-deg raking hard sun exposes fine leather grain micro-relief & verifies zero tiling periodicity across exact 4x4 grid
        add_directional_light(
            scene,
            "RakingSun",
            "SUN",
            location=(-2.4, -1.8, 1.05),
            target=(0.0, 0.0, 0.0),
            energy=7.8,
            size_or_angle=1.0,
        )
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=96, y_subdivisions=96, size=2.0, location=(0.0, 0.0, 0.0))
        plane = bpy.context.active_object
        rep = max(1e-4, args.top_tile_repeat)
        mat = build_pbr_material(
            "TopTile_Mat",
            args.maps_dir,
            uv_scale=(rep, rep),
            disp_scale=args.disp_scale * (2.0 / rep),
            normal_format=args.normal_format,
            normal_blend=0.0 if args.normal_blend <= 1e-4 else max(args.normal_blend, 0.50),
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        plane.data.materials.append(mat)
        add_adaptive_subsurf(plane, pixel_size=0.85, base_levels=1)
        # True orthographic top-down camera spanning exact rep x rep tiles edge-to-edge (size=2.0 -> ortho_scale=2.0)
        setup_camera(
            scene,
            location=(0.0, 0.0, 3.0),
            target=(0.0, 0.0, 0.0),
            res_x=R,
            res_y=R,
            ortho_scale=2.0,
        )
        render_shot(scene, os.path.join(args.out_dir, "06_topdown_4x4_tiling.png"))

    if "silhouette" in want:
        clear_scene_keep_images(scene)
        # Controlled -1.85 EV backlit exposure preserves deep black calfskin identity while keeping crisp 3D horizon relief
        scene.view_settings.exposure = args.exposure - 1.85
        set_world_hdri(
            scene,
            sd_hdri_dir,
            "studio_black_soft_light.exr",
            bg_dim=0.02,
            auto_ev=True,
            ev_offset=-0.35,
            target_key_phi_deg=90.0,
        )
        add_directional_light(
            scene,
            "BackRimKey",
            "AREA",
            location=(0.0, 0.95, 0.34),
            target=(0.0, 0.12, 0.0),
            energy=7.5,
            size_or_angle=(1.2, 0.25),
        )
        add_directional_light(
            scene,
            "SideRimFill",
            "AREA",
            location=(-0.78, 0.15, 0.42),
            target=(0.0, 0.12, 0.0),
            energy=1.8,
            size_or_angle=(0.75, 0.75),
        )
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=48, y_subdivisions=48, size=1.0, location=(0.0, 0.0, 0.0))
        plane = bpy.context.active_object
        mat = build_pbr_material(
            "Silhouette_Mat",
            args.maps_dir,
            uv_scale=(1.0, 1.0),
            disp_scale=args.disp_scale,
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        plane.data.materials.append(mat)
        add_adaptive_subsurf(plane, pixel_size=0.90, base_levels=1)
        setup_camera(
            scene,
            location=(0.02, -0.88, 0.142),
            target=(0.02, 0.18, 0.008),
            lens=145.0,
            res_x=int(R * 1.25),
            res_y=int(R * 0.703125),
        )
        render_shot(scene, os.path.join(args.out_dir, "_sil_raw.png"))

    if "diag_split" in want:
        clear_scene_keep_images(scene)
        scene.view_settings.exposure = args.exposure
        set_world_hdri(
            scene,
            sd_hdri_dir,
            "studio_03.exr",
            bg_dim=0.04,
            auto_ev=True,
            ev_offset=0.0,
            target_key_phi_deg=68.0,
        )
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=64, y_subdivisions=64, size=1.0, location=(0.0, 0.0, 0.0))
        plane = bpy.context.active_object
        add_adaptive_subsurf(plane, pixel_size=0.70, base_levels=1)
        setup_camera(
            scene,
            location=(0.02, -0.49, 0.41),
            target=(0.02, 0.125, 0.004),
            lens=72.0,
            res_x=int(R * 0.625),
            res_y=int(R * 0.46875),
        )
        # 1) Disp-Only (normal_blend=0)
        mat_disp = build_pbr_material(
            "Diag_DispOnly",
            args.maps_dir,
            uv_scale=(1.0, 1.0),
            disp_scale=args.disp_scale,
            normal_format=args.normal_format,
            normal_blend=0.0,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        plane.data.materials.clear()
        plane.data.materials.append(mat_disp)
        render_shot(scene, os.path.join(args.out_dir, "_diag_disp_only.png"))

        # 2) Disp + Normal
        mat_both = build_pbr_material(
            "Diag_DispNormal",
            args.maps_dir,
            uv_scale=(1.0, 1.0),
            disp_scale=args.disp_scale,
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        plane.data.materials.clear()
        plane.data.materials.append(mat_both)
        render_shot(scene, os.path.join(args.out_dir, "_diag_disp_normal.png"))

        # 3 & 4) Unlit BaseColor (Standard sRGB) & Unlit Roughness (true Raw linear 0..1)
        # Disable OIDN denoising & use clean 16 SPP on pure Emission passes (zero OIDN micro-grain blur, ~8x faster!)
        prev_vt = scene.view_settings.view_transform
        prev_ev = scene.view_settings.exposure
        prev_denoise = scene.cycles.use_denoising
        prev_samples = scene.cycles.samples
        scene.view_settings.exposure = 0.0
        scene.cycles.use_denoising = False
        scene.cycles.samples = 16
        for out_fn, chan, vt in [
            ("_diag_basecolor.png", "basecolor", "Standard"),
            ("_diag_roughness.png", "roughness", "Raw"),
        ]:
            scene.view_settings.view_transform = vt
            mat_aov = build_unlit_aov_material(
                f"Diag_{chan}",
                args.maps_dir,
                chan,
                uv_scale=(1.0, 1.0),
                disp_scale=args.disp_scale,
                ao_strength=args.ao_strength if chan == "basecolor" else 0.0,
                roughness_offset=args.roughness_offset if chan == "roughness" else 0.0,
            )
            plane.data.materials.clear()
            plane.data.materials.append(mat_aov)
            render_shot(scene, os.path.join(args.out_dir, out_fn))
        scene.view_settings.view_transform = prev_vt
        scene.view_settings.exposure = prev_ev
        scene.cycles.use_denoising = prev_denoise
        scene.cycles.samples = prev_samples

    compose_grids(args.out_dir, args, backend_short)


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    run_lookdev(parse_args(argv))
