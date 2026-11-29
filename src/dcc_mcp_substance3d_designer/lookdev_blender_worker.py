"""Blender 5.x Cycles OptiX headless PBR lookdev worker for dcc-mcp-substance3d-designer.

Executed inside Blender (`blender -b --python lookdev_blender_worker.py -- ...`).
Uses Blender's bundled numpy + bpy only (zero Pillow/third-party deps) to render up to
7 studio shots + labeled 3x2 contact sheet + 2x2 4-HDRI calibration matrix.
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
    "audit": "matball,cylinder,cloth,macro,hdri_cmp,top_tile,silhouette",
}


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
    p.add_argument("--exposure", type=float, default=0.25)
    p.add_argument("--uv-wrap", type=float, default=3.0)
    p.add_argument("--top-tile-repeat", type=float, default=3.5)
    return p.parse_args(argv)


def find_map(maps_dir: str, candidates: list[str]) -> str | None:
    for base in candidates:
        for ext in (".png", ".exr", ".tif", ".tiff", ".jpg"):
            fp = os.path.join(maps_dir, base + ext)
            if os.path.exists(fp):
                return fp
    return None


def configure_cycles_optix(scene, samples: int, view_transform: str, exposure: float) -> str:
    scene.render.engine = "CYCLES"
    prefs = bpy.context.preferences.addons["cycles"].preferences
    backend = "CPU"
    for dt in ("OPTIX", "CUDA", "HIP", "ONEAPI"):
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
        scene.cycles.device = "CPU"
    print(f"[Lookdev] Cycles backend: {backend}")

    scene.cycles.samples = samples
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.012
    scene.cycles.use_denoising = True
    try:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
        scene.cycles.denoising_use_gpu = True
        scene.cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"
    except Exception:
        pass
    scene.cycles.max_bounces = 8
    scene.cycles.diffuse_bounces = 4
    scene.cycles.glossy_bounces = 4
    scene.cycles.transmission_bounces = 4
    scene.cycles.transparent_max_bounces = 4

    try:
        scene.view_settings.view_transform = view_transform
    except Exception:
        scene.view_settings.view_transform = "Standard"
    try:
        scene.view_settings.look = "None"
    except Exception:
        pass
    scene.view_settings.exposure = exposure
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    return backend


def set_world_hdri(
    scene, sd_hdri_dir: str, hdri_name: str, strength: float = 1.0, rot_z_deg: float = 0.0, bg_dim: float = 0.04
):
    world = bpy.data.worlds.new("LookdevWorld")
    scene.world = world
    if not world.node_tree:
        world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()

    n_tc = nt.nodes.new("ShaderNodeTexCoord")
    n_mp = nt.nodes.new("ShaderNodeMapping")
    n_mp.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(rot_z_deg))
    n_env = nt.nodes.new("ShaderNodeTexEnvironment")

    hdri_path = hdri_name if os.path.isabs(hdri_name) else os.path.join(sd_hdri_dir, hdri_name)
    if not os.path.exists(hdri_path):
        fallback = os.path.join(sd_hdri_dir, "panorama_map.hdr")
        hdri_path = fallback if os.path.exists(fallback) else ""
    if hdri_path:
        img = bpy.data.images.load(hdri_path, check_existing=True)
        n_env.image = img

    n_bg_lit = nt.nodes.new("ShaderNodeBackground")
    n_bg_lit.inputs["Strength"].default_value = strength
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

    p_nm = find_map(maps_dir, ["normal", "normal_dx", "normal_gl"])
    if p_nm:
        n_nm = load_tex(nt, p_nm, "Non-Color", uv_out, (-480, -700))
        n_nmap = nt.nodes.new("ShaderNodeNormalMap")
        n_nmap.location = (20, -700)
        n_nmap.space = "TANGENT"
        n_nmap.inputs["Strength"].default_value = normal_blend if use_displacement else 1.0
        if normal_format == "dx":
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

    p_ht = find_map(maps_dir, ["height", "displacement", "disp"])
    if p_ht and use_displacement and disp_scale > 0.0:
        n_ht = load_tex(nt, p_ht, "Non-Color", uv_out, (-480, -960))
        n_disp = nt.nodes.new("ShaderNodeDisplacement")
        n_disp.location = (220, -420)
        n_disp.space = "OBJECT"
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
    mod.use_adaptive_subdivision = True
    mod.adaptive_pixel_size = pixel_size


def add_studio_floor(z_min: float = 0.0):
    bpy.ops.mesh.primitive_plane_add(size=18.0, location=(0.0, 0.0, z_min - 0.002))
    fl = bpy.context.active_object
    fl.name = "StudioFloor"
    fl.is_shadow_catcher = True
    return fl


def add_lookdev_ref_balls(grey_loc=(-0.74, -0.26, 0.085), chrome_loc=(-0.47, -0.42, 0.085), radius: float = 0.085):
    specs = [
        ("Ref_Grey18", grey_loc, (0.18, 0.18, 0.18, 1.0), 0.0, 0.52),
        ("Ref_Chrome", chrome_loc, (0.94, 0.94, 0.94, 1.0), 1.0, 0.015),
    ]
    for name, loc, col, met, rgh in specs:
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=24, radius=radius, location=loc)
        sp = bpy.context.active_object
        sp.name = name
        for p in sp.data.polygons:
            p.use_smooth = True
        mat = bpy.data.materials.new(name + "_Mat")
        if not mat.node_tree:
            mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        bsdf.inputs["Base Color"].default_value = col
        bsdf.inputs["Metallic"].default_value = met
        bsdf.inputs["Roughness"].default_value = rgh
        sp.data.materials.append(mat)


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


def setup_camera(scene, location, target, lens: float = 65.0, res_x: int = 1024, res_y: int = 1024):
    cam_data = bpy.data.cameras.new("LookdevCam")
    cam_data.lens = lens
    cam_data.clip_start = 0.005
    cam_data.clip_end = 100.0
    cam_obj = bpy.data.objects.new("LookdevCam", cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = mathutils.Vector(location)
    direction = mathutils.Vector(target) - cam_obj.location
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
        bpy.ops.import_scene.fbx(filepath=fp)
        return [o for o in bpy.context.scene.objects if o.type == "MESH"]
    # Fallback procedural UV sphere if official SD shapes dir is unavailable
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
# ZERO-DEPENDENCY PNG GRID COMPOSER (uses Blender bpy.data.images + numpy)
# =============================================================================
def _load_rgb_u8(path: str) -> np.ndarray:
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size[0], img.size[1]
        arr = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(arr)
        rgb = arr.reshape(h, w, 4)[::-1, :, :3]  # Flip Blender bottom-up to top-down
        return np.clip(np.round(rgb * 255.0), 0, 255).astype(np.uint8)
    finally:
        bpy.data.images.remove(img)


def _resize_crop_rgb(arr: np.ndarray, tw: int, th: int) -> np.ndarray:
    ih, iw = arr.shape[:2]
    target_ar = tw / th
    cur_ar = iw / ih
    if cur_ar > target_ar:
        nw = max(1, int(round(ih * target_ar)))
        x0 = (iw - nw) // 2
        arr = arr[:, x0 : x0 + nw]
    else:
        nh = max(1, int(round(iw / target_ar)))
        y0 = (ih - nh) // 2
        arr = arr[y0 : y0 + nh, :]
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


def _write_png_rgb(path: str, rgb: np.ndarray) -> None:
    h, w = rgb.shape[:2]
    raw = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as handle:
        handle.write(png)


def compose_grids(out_dir: str) -> None:
    # 1. Compose 2x2 multi-HDRI calibration matrix
    hdri_files = [
        os.path.join(out_dir, "_hdri_tomoco.png"),
        os.path.join(out_dir, "_hdri_daylight.png"),
        os.path.join(out_dir, "_hdri_hardsun.png"),
        os.path.join(out_dir, "_hdri_darkrim.png"),
    ]
    if all(os.path.exists(p) for p in hdri_files):
        tiles = [_load_rgb_u8(p) for p in hdri_files]
        th, tw = tiles[0].shape[:2]
        grid = np.full((th * 2, tw * 2, 3), 16, dtype=np.uint8)
        grid[0:th, 0:tw] = tiles[0]
        grid[0:th, tw : tw * 2] = tiles[1]
        grid[th : th * 2, 0:tw] = tiles[2]
        grid[th : th * 2, tw : tw * 2] = tiles[3]
        # Crisp 2px neutral divider lines
        grid[th - 1 : th + 1, :] = 32
        grid[:, tw - 1 : tw + 1] = 32
        _write_png_rgb(os.path.join(out_dir, "05_grazing_hdri_compare.png"), grid)
        for p in hdri_files:
            os.remove(p)
        print("[Lookdev] Saved 2x2 multi-HDRI matrix: 05_grazing_hdri_compare.png")

    # 2. Compose 3x2 (or 2x2) studio contact sheet
    sheet_candidates = [
        "01_sd_matball_tomoco.png",
        "02_sd_cylinder_camera_wrap.png",
        "03_sd_cloth_drape.png",
        "06_topdown_4x4_tiling.png",
        "04_macro_logo_true_disp.png",
        "07_silhouette_8deg_disp.png",
    ]
    avail = [os.path.join(out_dir, fn) for fn in sheet_candidates if os.path.exists(os.path.join(out_dir, fn))]
    if len(avail) >= 2:
        cols = 3 if len(avail) >= 5 else 2
        rows = (len(avail) + cols - 1) // cols
        tw, th = 720, 540
        sheet = np.full((rows * th, cols * tw, 3), 18, dtype=np.uint8)
        for idx, fp in enumerate(avail):
            tile = _resize_crop_rgb(_load_rgb_u8(fp), tw, th)
            cx = (idx % cols) * tw
            cy = (idx // cols) * th
            sheet[cy : cy + th, cx : cx + tw] = tile
        _write_png_rgb(os.path.join(out_dir, "lookdev_contact_sheet.png"), sheet)
        print(f"[Lookdev] Saved {cols}x{rows} contact sheet: lookdev_contact_sheet.png")


def run_lookdev(args):
    shot_str = args.shots.strip() if args.shots.strip() else PRESET_MAP[args.preset]
    want = {s.strip().lower() for s in shot_str.split(",") if s.strip()}
    os.makedirs(args.out_dir, exist_ok=True)
    sd_hdri_dir = os.path.join(args.sd_view3d_dir, "maps")
    sd_shapes_dir = os.path.join(args.sd_view3d_dir, "shapes")
    R = args.res

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    configure_cycles_optix(scene, args.samples, args.view_transform, args.exposure)

    if "matball" in want:
        clear_scene_keep_images(scene)
        set_world_hdri(scene, sd_hdri_dir, "tomoco_studio.exr", strength=1.55, rot_z_deg=115.0, bg_dim=0.045)
        meshes = import_sd_shape(sd_shapes_dir, "Mat Ball.FBX")
        uv_t = args.uv_wrap * 0.85
        mat = build_pbr_material(
            "SD_MatBall_Mat",
            args.maps_dir,
            uv_scale=(uv_t, uv_t),
            disp_scale=args.disp_scale / max(1.0, uv_t),
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        for o in meshes:
            o.data.materials.clear()
            o.data.materials.append(mat)
            add_adaptive_subsurf(o, pixel_size=0.85, base_levels=1)
        add_lookdev_ref_balls()
        add_studio_floor(0.0)
        setup_camera(scene, location=(1.05, -2.18, 1.18), target=(-0.09, -0.04, 0.45), lens=56.0, res_x=R, res_y=R)
        render_shot(scene, os.path.join(args.out_dir, "01_sd_matball_tomoco.png"))

    if "cylinder" in want:
        clear_scene_keep_images(scene)
        set_world_hdri(scene, sd_hdri_dir, "Soft_1Front_2Backs.exr", strength=1.25, rot_z_deg=-40.0, bg_dim=0.035)
        meshes = import_sd_shape(sd_shapes_dir, "Rounded Cylinder.fbx")
        uv_t = args.uv_wrap
        mat = build_pbr_material(
            "SD_Cyl_Mat",
            args.maps_dir,
            uv_scale=(uv_t * 1.15, uv_t * 0.90),
            disp_scale=args.disp_scale / max(1.0, uv_t),
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        for o in meshes:
            o.data.materials.clear()
            o.data.materials.append(mat)
            add_adaptive_subsurf(o, pixel_size=0.75, base_levels=2)
        add_studio_floor(0.0)
        setup_camera(scene, location=(0.38, -1.55, 0.68), target=(0.0, 0.0, 0.50), lens=72.0, res_x=R, res_y=R)
        render_shot(scene, os.path.join(args.out_dir, "02_sd_cylinder_camera_wrap.png"))

    if "cloth" in want:
        clear_scene_keep_images(scene)
        set_world_hdri(scene, sd_hdri_dir, "studio_white_soft_light.exr", strength=1.18, rot_z_deg=25.0, bg_dim=0.045)
        meshes = import_sd_shape(sd_shapes_dir, "Cloth.fbx")
        uv_t = args.uv_wrap * 0.90
        mat = build_pbr_material(
            "SD_Cloth_Mat",
            args.maps_dir,
            uv_scale=(uv_t, uv_t),
            disp_scale=args.disp_scale / max(1.0, uv_t),
            normal_format=args.normal_format,
            normal_blend=args.normal_blend,
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        for o in meshes:
            o.data.materials.clear()
            o.data.materials.append(mat)
            add_adaptive_subsurf(o, pixel_size=0.90, base_levels=0)
        add_studio_floor(0.0)
        setup_camera(scene, location=(0.58, -1.72, 0.94), target=(0.0, 0.04, 0.37), lens=62.0, res_x=R, res_y=R)
        render_shot(scene, os.path.join(args.out_dir, "03_sd_cloth_drape.png"))

    if "macro" in want:
        clear_scene_keep_images(scene)
        set_world_hdri(scene, sd_hdri_dir, "studio_03.exr", strength=1.25, rot_z_deg=60.0, bg_dim=0.04)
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
        setup_camera(
            scene,
            location=(0.0, -0.58, 0.27),
            target=(0.0, 0.06, 0.0),
            lens=75.0,
            res_x=int(R * 0.625),
            res_y=int(R * 0.46875),
        )
        for out_fn, h_name, h_str, h_rot in [
            ("_hdri_tomoco.png", "tomoco_studio.exr", 1.75, 110.0),
            ("_hdri_daylight.png", "interior_atelier_soft_daylight.exr", 0.38, 55.0),
            ("_hdri_hardsun.png", "studio_white_hard_sunlight.exr", 0.50, 130.0),
            ("_hdri_darkrim.png", "studio_black_soft_light.exr", 1.55, 165.0),
        ]:
            set_world_hdri(scene, sd_hdri_dir, h_name, strength=h_str, rot_z_deg=h_rot, bg_dim=0.04)
            render_shot(scene, os.path.join(args.out_dir, out_fn))

    if "top_tile" in want:
        clear_scene_keep_images(scene)
        set_world_hdri(scene, sd_hdri_dir, "tomoco_studio.exr", strength=0.45, rot_z_deg=45.0, bg_dim=0.04)
        add_directional_light(
            scene,
            "RakingSun",
            "SUN",
            location=(-1.4, -1.2, 1.05),
            target=(0.0, 0.0, 0.0),
            energy=4.5,
            size_or_angle=2.2,
        )
        bpy.ops.mesh.primitive_grid_add(x_subdivisions=96, y_subdivisions=96, size=2.0, location=(0.0, 0.0, 0.0))
        plane = bpy.context.active_object
        rep = args.top_tile_repeat
        mat = build_pbr_material(
            "TopTile_Mat",
            args.maps_dir,
            uv_scale=(rep, rep),
            disp_scale=args.disp_scale * (2.0 / rep),
            normal_format=args.normal_format,
            normal_blend=max(args.normal_blend, 0.55),
            ao_strength=args.ao_strength,
            roughness_offset=args.roughness_offset,
            use_displacement=True,
        )
        plane.data.materials.append(mat)
        add_adaptive_subsurf(plane, pixel_size=0.85, base_levels=1)
        setup_camera(scene, location=(0.0, -0.001, 3.15), target=(0.0, 0.0, 0.0), lens=58.0, res_x=R, res_y=R)
        render_shot(scene, os.path.join(args.out_dir, "06_topdown_4x4_tiling.png"))

    if "silhouette" in want:
        clear_scene_keep_images(scene)
        set_world_hdri(scene, sd_hdri_dir, "studio_black_soft_light.exr", strength=0.85, rot_z_deg=180.0, bg_dim=0.025)
        add_directional_light(
            scene,
            "BackRimKey",
            "AREA",
            location=(0.0, 0.95, 0.34),
            target=(0.0, 0.12, 0.0),
            energy=28.0,
            size_or_angle=(1.2, 0.25),
        )
        add_directional_light(
            scene,
            "SideFill",
            "AREA",
            location=(-0.75, -0.30, 0.45),
            target=(0.0, 0.12, 0.0),
            energy=4.5,
            size_or_angle=(0.8, 0.8),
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
            location=(0.02, -0.88, 0.155),
            target=(0.02, 0.12, 0.005),
            lens=145.0,
            res_x=int(R * 1.25),
            res_y=int(R * 0.703125),
        )
        render_shot(scene, os.path.join(args.out_dir, "07_silhouette_8deg_disp.png"))

    compose_grids(args.out_dir)


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    run_lookdev(parse_args(argv))
