"""Build (or open) a Solaris scene, render it in Karma, and export it with the Web Export node.

    hython -B tests/hou/karma_scene.py --out DIR                 the scene built below
    hython -B tests/hou/karma_scene.py --out DIR --hip shot.hip  your own scene
                                       [--node /stage/OUT]       (else the display node)

Unlike fixtures/stage/shot.usda, which pxr writes, every prim here comes out of a Houdini node:
SOP geometry, Karma MaterialX, the Light, Dome Light and Camera LOPs, Karma render settings.
That is the difference this test is for.

DIR gets web/ (what Export wrote), karma.png (Karma's own frame) and expected.json, what the page
must show. expected.json is read from the composed stage with pxr alone, never from webexport, so
the exporter cannot mark its own work. tests/browser/scene.mjs does the comparing.

The scene is never saved: a --hip file is opened, read and left as it was.
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import time
import zlib
from pathlib import Path

import hou
from pxr import Usd, UsdGeom, UsdLux, UsdRender, UsdShade

REPO = Path(__file__).resolve().parents[2]
TYPE = "mythandlogic::web_export::1.0"
WIDTH, HEIGHT = 640, 360


def write_png(path: Path, pixel, size=128) -> str:
    raw = b"".join(b"\0" + bytes(v for x in range(size) for v in pixel(x, y)) for y in range(size))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path.as_posix()


def put(node, **parms):
    """Set parameters by name; a name this build does not have stops the test."""
    for name, value in parms.items():
        parm = node.parmTuple(name) if isinstance(value, tuple) else node.parm(name)
        if parm is None:
            raise RuntimeError(f"{node.type().name()} has no parameter {name} on {hou.applicationVersionString()}")
        parm.set(value)
    return node


def build(tex: Path):
    """Returns the last LOP. A floor, a textured toy, a metal ball that moves, four lights, a camera."""
    tex.mkdir(parents=True, exist_ok=True)
    checker = write_png(tex / "checker.png", lambda x, y: (200, 90, 50) if (x // 16 + y // 16) % 2 else (240, 225, 200))
    rough = write_png(tex / "rough.png", lambda x, y: (60 + x,) * 3)
    hou.playbar.setFrameRange(1, 24)

    obj = hou.node("/obj")

    def sop(name, kind, unwrap=False, **parms):
        geo = obj.createNode("geo", name)
        last = put(geo.createNode(kind), **parms)
        if unwrap:
            uvs = geo.createNode("uvunwrap")
            uvs.setInput(0, last)
            last = uvs
        normal = geo.createNode("normal")
        normal.setInput(0, last)
        normal.setDisplayFlag(True)
        normal.setRenderFlag(True)
        return normal

    floor = sop("floor", "grid", size=(12.0, 12.0))
    toy = sop("toy", "testgeometry_pighead")
    ball = sop("ball", "sphere", type="polymesh", rad=(0.6, 0.6, 0.6), freq=1, rows=32, cols=48)
    crate = sop("crate", "box", unwrap=True, size=(1.1, 1.1, 1.1))

    net = hou.node("/stage")
    tail = None

    def lop(kind, name, **parms):
        nonlocal tail
        node = net.createNode(kind, name)
        if tail is not None:
            node.setInput(0, tail)
        put(node, **parms)
        tail = node
        return node

    for name, node in (("floor", floor), ("toy", toy), ("ball", ball), ("crate", crate)):
        lop("sopimport", f"import_{name}", soppath=node.path(), pathprefix=f"/scene/geo/{name}")

    lop("xform", "place_toy", primpattern="/scene/geo/toy", t=(-1.4, 0.9, 0.0))
    lop("xform", "place_crate", primpattern="/scene/geo/crate", t=(1.6, 0.55, -0.4), r=(0.0, 25.0, 0.0))
    move = lop("xform", "move_ball", primpattern="/scene/geo/ball", t=(0.3, 0.6, 1.2))
    move.parm("ty").setExpression("0.6 + 0.8 * abs(sin($F * 7.5))")

    lib = lop("materiallibrary", "looks", matpathprefix="/scene/looks/")

    def surface(name, **parms):
        return put(lib.createNode("mtlxstandard_surface", name), **parms)

    def image(name, file, signature):
        return put(lib.createNode("mtlximage", name), file=file, signature=signature)

    surface("clay", base_color=(0.42, 0.42, 0.45), specular_roughness=0.6)
    surface("skin", base_color=(0.85, 0.42, 0.36), specular_roughness=0.35)
    surface("brass", base_color=(0.95, 0.72, 0.30), metalness=1.0, specular_roughness=0.18)
    painted = surface("painted")
    painted.setNamedInput("base_color", image("checker", checker, "color3"), "out")
    painted.setNamedInput("specular_roughness", image("rough", rough, "default"), "out")
    lib.parm("materials").set(4)
    for i, (mat, prim) in enumerate((("clay", "floor"), ("skin", "toy"), ("brass", "ball"), ("painted", "crate")), 1):
        put(lib, **{f"matnode{i}": mat, f"matpath{i}": mat, f"assign{i}": 1, f"geopath{i}": f"/scene/geo/{prim}"})

    lop("light::2.0", "key", primpath="/scene/lights/key", lighttype="UsdLuxRectLight", t=(3.5, 4.5, 3.5),
        r=(-42.0, 45.0, 0.0), xn__inputsintensity_i0a=1.0, xn__inputsexposure_vya=4.0,
        xn__inputswidth_zta=2.0, xn__inputsheight_mva=2.0)
    lop("light::2.0", "lamp", primpath="/scene/lights/lamp", lighttype="UsdLuxSphereLight", t=(-3.5, 3.0, 1.5),
        xn__inputsintensity_i0a=1.0, xn__inputsexposure_vya=5.0, xn__inputsradius_mva=0.2)
    lop("distantlight::2.0", "sun", primpath="/scene/lights/sun", r=(-50.0, -30.0, 0.0), xn__inputsintensity_i0a=1.0)
    lop("domelight::3.0", "sky", primpath="/scene/lights/sky",
        xn__inputstexturefile_r3ah=(REPO / "fixtures" / "stage" / "env" / "sky.hdr").as_posix(),
        xn__inputsintensity_i0a=0.5)
    lop("camera", "shot_cam", primpath="/scene/cameras/shot_cam", t=(0.0, 2.6, 8.0), r=(-12.0, 0.0, 0.0),
        focalLength=40.0)
    lop("karmarendersettings", "karma", camera="/scene/cameras/shot_cam")
    return tail


# --------------------------------------------------------------------------- what the page must show

LIGHTS = {"RectLight": "rect", "DiskLight": "rect", "SphereLight": "punctual", "DistantLight": "punctual",
          "CylinderLight": "punctual", "DomeLight": "dome", "DomeLight_1": "dome"}


def drawn(prim, purposes=(UsdGeom.Tokens.default_, UsdGeom.Tokens.render)) -> bool:
    image = UsdGeom.Imageable(prim)
    return bool(image) and image.ComputeVisibility() != "invisible" and image.ComputePurpose() in purposes


def expect(stage: Usd.Stage) -> dict:
    """Facts about the composed stage, from pxr alone."""
    lights = {"rect": 0, "punctual": 0, "dome": 0}
    meshes, points, moving, textures = [], 0, [], set()
    for prim in stage.Traverse(Usd.TraverseInstanceProxies()):
        if prim.GetTypeName() in LIGHTS and drawn(prim):
            lights[LIGHTS[prim.GetTypeName()]] += 1
        if prim.IsA(UsdGeom.Mesh) and drawn(prim):
            meshes.append(str(prim.GetPath()))
            points += len(UsdGeom.Mesh(prim).GetPointsAttr().Get() or [])
        if prim.IsA(UsdGeom.Xformable) and UsdGeom.Xformable(prim).TransformMightBeTimeVarying():
            moving.append(str(prim.GetPath()))
        if prim.IsA(UsdShade.Shader):
            for shader_input in UsdShade.Shader(prim).GetInputs():
                value = shader_input.Get()
                if hasattr(value, "path") and value.path:
                    textures.add(os.path.basename(value.path))
    settings = UsdRender.Settings.GetStageRenderSettings(stage)
    targets = settings.GetCameraRel().GetForwardedTargets() if settings else []
    cameras = [p for p in stage.Traverse() if p.IsA(UsdGeom.Camera)]
    camera = stage.GetPrimAtPath(targets[0]) if targets else (cameras[0] if len(cameras) == 1 else None)
    out = {"lights": lights, "meshes": len(meshes), "points": points, "moving": moving,
           "textures": sorted(textures), "camera": None,
           "metersPerUnit": UsdGeom.GetStageMetersPerUnit(stage), "upAxis": UsdGeom.GetStageUpAxis(stage)}
    if camera:
        world = UsdGeom.Xformable(camera).ComputeLocalToWorldTransform(Usd.TimeCode(hou.frame()))
        out["camera"] = {"path": str(camera.GetPath()), "position": list(world.ExtractTranslation())}
    return out


def render_karma(lop, camera: str | None, path: Path) -> dict:
    """Karma's own frame of the same LOP, in the background process Houdini uses (husk)."""
    rop = lop.parent().createNode("usdrender_rop", "karma_reference")
    try:
        rop.setInput(0, lop)
        put(rop, renderer="BRAY_HdKarma", outputimage=path.as_posix(), override_res="specific",
            res_user1=WIDTH, res_user2=HEIGHT)
        if camera:
            put(rop, override_camera=camera)
        begin = time.time()
        rop.render(frame_range=(hou.frame(), hou.frame()))
        return {"seconds": round(time.time() - begin, 1), "written": path.is_file(), "errors": list(rop.errors())}
    except hou.Error as exc:
        return {"written": False, "errors": [str(exc)[:600]]}
    finally:
        rop.destroy()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--hip", type=Path)
    ap.add_argument("--node", help="the LOP to export; default is the display node of /stage")
    ap.add_argument("--cache", action="store_true", help="put a Cache LOP (Always Cache All Frames) before the export")
    ap.add_argument("--no-karma", action="store_true", help="skip the Karma frame")
    a = ap.parse_args(argv)
    out = a.out.resolve()
    web = out / "web"
    web.mkdir(parents=True, exist_ok=True)

    if a.hip:
        hou.hipFile.load(str(a.hip.resolve()), suppress_save_prompt=True, ignore_load_warnings=True)
        lop = hou.node(a.node) if a.node else hou.node("/stage").displayNode()
        if lop is None or not isinstance(lop, hou.LopNode):
            print(f"no LOP to export at {a.node or 'the display flag of /stage'}", file=sys.stderr)
            return 2
        while lop.type().name().startswith("mythandlogic::web_export") and lop.inputs():
            lop = lop.inputs()[0]  # the scene is what feeds the node, not the node's own output
    else:
        lop = build(out / "tex")
    hou.setFrame(hou.playbar.frameRange()[0])

    if hou.nodeType(hou.lopNodeTypeCategory(), TYPE) is None:
        hou.hda.installFile(str(REPO / "houdini" / "otls" / "web_export.hda"), force_use_assets=True)
    node = lop.parent().createNode(TYPE, "web_export_test")
    node.setInput(0, lop)
    for parm in ("fmt_usd", "fmt_x3d", "fmt_usdz"):
        node.parm(parm).set(0)
    node.parm("fmt_gltf").set(1)
    node.parm("outdir").set(web.as_posix())

    if a.cache:
        cache = lop.parent().createNode("cache", "cache_test")
        cache.setInput(0, lop)
        put(cache, behavior="all")
        lop = cache
    lop.cook(force=True)
    if lop.stage() is None:
        print(f"{lop.path()} has no stage: {lop.errors()}", file=sys.stderr)
        return 2
    expected = expect(lop.stage())
    # a LOP can move without a single time sample on its stage: Houdini recooks it for every frame
    expected["moves"] = bool(expected["moving"]) or lop.isTimeDependent()
    before = sorted(p.name for p in web.iterdir())
    node.parm("check").pressButton()
    checked = node.parm("report").unexpandedString()
    wrote_on_check = sorted(p.name for p in web.iterdir()) != before
    node.parm("export").pressButton()

    import webexport
    expected.update({
        "houdini": hou.applicationVersionString(),
        "webexport": Path(webexport.__file__).resolve().is_relative_to(REPO),  # this checkout, not an installed one
        "checkReport": checked,
        "checkWroteFiles": wrote_on_check,
        "report": node.parm("report").unexpandedString(),
        "verdict": {0: "GO", 1: "GO, WITH NOTES", 2: "FIX FIRST"}[node.parm("check_verdict").eval()],
        "files": sorted(p.name for p in web.iterdir()),
    })
    if not a.no_karma:
        camera = expected["camera"]["path"] if expected["camera"] else None
        expected["karma"] = render_karma(lop, camera, out / "karma.png")
    (out / "expected.json").write_text(json.dumps(expected, indent=1), encoding="utf-8", newline="\n")
    print(expected["report"])
    print(json.dumps({k: v for k, v in expected.items() if "eport" not in k}, indent=1))
    return 0 if any(f.endswith(".glb") for f in expected["files"]) else 1


if __name__ == "__main__":
    sys.exit(main())
