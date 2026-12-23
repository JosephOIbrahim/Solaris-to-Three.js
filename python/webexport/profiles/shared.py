"""Losses the glTF and X3D files have in common, read with the writers' own readers.

stage_items() is what check() reports. settle() is the writer's side: after a file is written it
compares what was drawn with what was written, and whatever is missing goes in the report. A gap
nobody thought of still ends up in front of the artist, instead of behind a GO.
"""
from __future__ import annotations

from pxr import Usd, UsdGeom, UsdShade

from ..inventory import Inventory, one_frame_only
from ..lights import AREA, PUNCTUAL, light_linked, link_targets, links_light, links_shadow, lost_shaping
from ..meshes import attr_value, display_color, drawn, material_parts
from ..report import LossItem, LossReport
from ..surfaces import MATERIALS, STAND_IN, gltf_maps, losses, read_look, stand_in_wanted, x3d_maps

NAMES = {"gltf": "glTF", "x3d": "X3D"}


def _item(severity, feature, paths, becomes, fix=None, of=None) -> LossItem:
    paths = list(paths)
    return LossItem(severity, feature, len(paths), paths[:3], becomes, fix, of)


def _lines(lost: dict[str, list[str]]) -> list[str]:
    return [f"{path} ({', '.join(names)})" for path, names in lost.items()]


def material_losses(stage: Usd.Stage, inv: Inventory, fmt: str, tc: Usd.TimeCode) -> dict[str, list[str]]:
    """material path -> the inputs this format drops. Materials with no readable shader have their own line."""
    out = {}
    for fact in inv.materials:
        prim = stage.GetPrimAtPath(fact.path)
        if not prim:
            continue
        look = read_look(UsdShade.Material(prim), tc, fmt)
        if fact.kind == "other" and not look.source:
            continue
        lost = losses(look, fmt)
        if lost:
            out[fact.path] = lost
    return out


def _material_item(lost: dict[str, list[str]], fmt: str) -> LossItem:
    return _item("changes", "material_input", _lines(lost), f"left out; the {NAMES[fmt]} file has no place for it",
                 "bake it into the colour, roughness, metallic or normal map")


def one_frame_items(stage) -> list[LossItem]:
    """What moves in Houdini but reaches every format as a single frame."""
    frozen = one_frame_only(stage)
    return [_item("changes", "one_frame", frozen, "one frame only, the one Houdini is on",
                  "to keep the motion, add a Cache LOP set to Always Cache All Frames above Web Export")] if frozen else []


def translations(stage: Usd.Stage | None, inv: Inventory, tc: Usd.TimeCode) -> dict:
    """material path -> its look, for each one glTF draws from the renderer's own surface."""
    looks = {}
    for fact in inv.materials if stage is not None else ():
        prim = stage.GetPrimAtPath(fact.path)
        if prim and (look := read_look(UsdShade.Material(prim), tc)).source:
            looks[fact.path] = look
    return looks


def translated_items(looks: dict, inv: Inventory) -> list[LossItem]:
    """One row for each thing to know about translated materials, naming every material it is true of.

    The lists come from the same Surface the writer puts in the file.
    """
    beside = {m.path for m in inv.materials if m.kind != "other"}
    rows: dict[tuple, list[str]] = {}
    for path, look in looks.items():
        parts = ["glass: it bends what is behind it, but shows no other glass through it, and has no caustics or shadow"
                 if look.transmission > 0.0 else "the nearest web material"]
        if look.transmission > 0.0 and not look.thin:
            parts.append("thickness is estimated from the shape")
        parts += look.approx
        lost = losses(look, "gltf")
        if lost:
            parts.append("left out: " + ", ".join(lost))
        rows.setdefault((look.source, "; ".join(parts), path in beside), []).append(path)
    return [_item("changes", "renderer_translated", paths, f"{source} translated to {what}",
                  f"compare it with your render. To use its stand-in instead, set {MATERIALS} to {STAND_IN} on the material"
                  if has_stand_in else "compare it with your render", len(inv.materials))
            for (source, what, has_stand_in), paths in rows.items()]


def left_behind_items(inv: Inventory, stage: Usd.Stage | None = None, fmt: str = "", looks: dict | None = None) -> list[LossItem]:
    """The materials whose own renderer's surface gives way to the stand-in beside it: one row per reason."""
    looks = looks or {}
    found: dict[str, list[str]] = {}  # what to say -> materials
    for m in inv.materials:
        if not m.left_behind or m.path in looks:
            continue
        stand_in = "UsdPreviewSurface" if m.kind == "preview" else "MaterialX surface"
        theirs = " or ".join(m.left_behind)
        look = read_look(UsdShade.Material(stage.GetPrimAtPath(m.path))) if stage is not None and fmt == "gltf" else None
        why = look.blocked if look else []
        flat = ", which is one flat colour with no texture" if look and not look.maps else ""
        chosen = fmt == "gltf" and stage is not None and stand_in_wanted(UsdShade.Material(stage.GetPrimAtPath(m.path)))
        if chosen:
            say = f"{MATERIALS} asks for the {stand_in}, so its {theirs} is not used"
        elif why:
            say = (f"its {theirs} can't be translated because of {', '.join(why)}, so it shows the {stand_in} beside it{flat}. "
                   "Bake that to a PNG or JPEG file to have it translated")
        else:
            say = f"the web can't draw its {theirs}, so it shows the {stand_in} beside it. Check that it looks right"
        found.setdefault(say, []).append(m.path)
    return [_item("changes", "renderer_surface", paths, "the stand-in beside it, which only looks like the render if someone made it so",
                  say, len(inv.materials)) for say, paths in found.items()]


def linked_items(stage: Usd.Stage, lights: list) -> list[LossItem]:
    """Lights Houdini aims at some objects only: a browser has no such links."""
    linked = [light.path for light in lights if light_linked(stage.GetPrimAtPath(light.path))]
    return [_item("changes", "light_linking", linked, "left out; every light hits every object",
                  "expect it brighter: lower the exposure, or export with fewer lights", len(lights))] if linked else []


def page_link_items(stage: Usd.Stage, lights: list) -> list[LossItem]:
    """What the exported three.js page does with linked lights. Any other viewer of the .glb ignores links."""
    prims = {light.path: stage.GetPrimAtPath(light.path) for light in lights}
    linked = [path for path, prim in prims.items() if links_light(prim)]
    shadows = [path for path, prim in prims.items() if links_shadow(prim)]
    parts = sorted({str(t) for path in linked for t in link_targets(prims[path])
                    if (part := stage.GetPrimAtPath(t.GetPrimPath())) and part.IsA(UsdGeom.Subset)})
    items = []
    if linked:
        items.append(_item("note", "light_links", linked, "kept in the exported page: each light skips what it skips in Houdini. "
                           "Another viewer lights every object", of=len(lights)))
    if shadows:
        items.append(_item("changes", "shadow_linking", shadows, "left out; the choice of which objects cast its shadow is ignored", None, len(lights)))
    if parts:
        items.append(_item("changes", "light_link_part", parts, "ignored; a light takes or skips a whole mesh",
                           "split the mesh to light its parts apart"))
    return items


def stage_items(stage: Usd.Stage | None, inv: Inventory, fmt: str, tc: Usd.TimeCode) -> list[LossItem]:
    if stage is None:
        return []
    items, shapes, nested, skinned, colours, no_uv = [], [], [], [], [], []
    other_uv: list[str] = []
    surfaces: dict[str, str | None] = {}  # material path -> the UV set its image maps ask for, "" for any
    for prim in drawn(stage, tc):
        path = str(prim.GetPath())
        if prim.IsA(UsdGeom.PointInstancer):
            nested.append(path)
            continue
        if not prim.IsA(UsdGeom.Mesh):
            shapes.append(f"{prim.GetTypeName()} {path}")
            continue
        primvars = UsdGeom.PrimvarsAPI(prim)
        joints = primvars.GetPrimvar("skel:jointIndices")
        if joints and joints.HasValue():
            skinned.append(path)
        mapped = bare = False
        asked = []
        for _, material, _faces in material_parts(prim):
            if material is None:
                bare = True
                continue
            key = str(material.GetPath())
            if key not in surfaces:
                look = read_look(material, tc, fmt)
                kept = (gltf_maps if fmt == "gltf" else x3d_maps)(look)[0]
                surfaces[key] = next((ref.uv for ref in kept.values() if ref.uv), "") if look.maps else None
            mapped = mapped or surfaces[key] is not None
            asked.append(surfaces[key])
        if bare:
            opacity = primvars.FindPrimvarWithInheritance("displayOpacity")
            faded = opacity and opacity.HasValue() and any(v < 1.0 for v in attr_value(opacity.GetAttr(), tc) or ())
            if display_color(prim)[1] or faded:
                colours.append(path)
        if mapped and not any(p.HasValue() and p.GetTypeName().type.typeName in ("VtArray<GfVec2f>", "VtArray<GfVec2d>",
                                                                                "VtArray<GfVec2h>")
                              for p in primvars.GetPrimvarsWithValues()):
            no_uv.append(path)
        elif missing := sorted({name for name in asked if name and not primvars.GetPrimvar(name).HasValue()}):
            other_uv.append(f"{path} ({', '.join(missing)})")
    if shapes:
        items.append(_item("changes", "not_a_mesh", shapes, "dropped; only polygon meshes are written",
                           "convert it to polygons before the export"))
    if nested:
        items.append(_item("changes", "nested_instancer", nested, "dropped; one level of instancing is written",
                           "flatten the inner instancer"))
    if skinned:
        items.append(_item("changes", "skinning", skinned, "the undeformed mesh; skeletons are not written",
                           "bake the pose into the points"))
    if colours:
        items.append(_item("changes", "display_color", colours, "one flat colour; it varies over the surface",
                           "bake it to a texture"))
    if no_uv:
        items.append(_item("changes", "no_uv", no_uv, "its texture cannot be placed without UVs",
                           "add UVs in Houdini"))
    if other_uv:
        items.append(_item("changes", "uv_set", other_uv, "the mesh does not have the UV set its texture asks for, so its main UVs are used",
                           "add that UV set, or name the right one in the material"))
    told = translations(stage, inv, tc) if fmt == "gltf" else {}  # their own rows say what they lose
    lost = {path: names for path, names in material_losses(stage, inv, fmt, tc).items() if path not in told}
    if lost:
        items.append(_material_item(lost, fmt))
    shaped = {}
    for light in inv.lights:
        prim = stage.GetPrimAtPath(light.path)
        carried = PUNCTUAL if fmt == "x3d" else (*PUNCTUAL, *AREA)
        if prim and light.type in carried:
            names = lost_shaping(prim, fmt == "gltf" and light.type in PUNCTUAL, tc)
            if names:
                shaped[light.path] = names
    if shaped:
        items.append(_item("changes", "light_shaping", _lines(shaped), "the light shines unshaped"))
    kinds = PUNCTUAL if fmt == "x3d" else (*PUNCTUAL, *AREA, "DomeLight", "DomeLight_1")
    rows = page_link_items if fmt == "gltf" else linked_items
    return items + rows(stage, [light for light in inv.lights if light.type in kinds])


class Ledger:
    """What a writer actually put in the file, ticked off while it writes."""

    def __init__(self):
        self.written: set[str] = set()           # mesh paths
        self.lost: dict[str, list[str]] = {}     # material path -> inputs dropped, over every look read
        self.sheared: list[str] = []             # moving prims whose shear no node transform can hold

    def material(self, material, lost: list[str]) -> None:
        if material and lost:
            names = self.lost.setdefault(str(material.GetPath()), [])
            names += [n for n in lost if n not in names]


def settle(report: LossReport, ledger: Ledger, stage: Usd.Stage, inv: Inventory, fmt: str,
           tc: Usd.TimeCode) -> LossReport:
    """The report, plus anything drawn on the stage that did not reach the file and was not reported."""
    missing = []
    for prim in drawn(stage, tc):
        if prim.IsA(UsdGeom.Mesh) and str(prim.GetPath()) not in ledger.written:
            mesh = UsdGeom.Mesh(prim)
            if attr_value(mesh.GetPointsAttr(), tc) and attr_value(mesh.GetFaceVertexCountsAttr(), tc):
                missing.append(str(prim.GetPath()))
    reported = material_losses(stage, inv, fmt, tc)
    extra = {}
    for path, names in ledger.lost.items():
        new = [n for n in names if n not in reported.get(path, ())]
        if new:
            extra[path] = new
    items = []
    if missing:
        items.append(_item("changes", "mesh_not_written", missing, f"missing from the {NAMES[fmt]} file"))
    if extra:
        items.append(_material_item(extra, fmt))
    if ledger.sheared:
        items.append(_item("changes", "shear", ledger.sheared, "the nearest move, turn and scale, without the shear",
                           "bake the shear into the points"))
    if not items:
        return report
    return LossReport.from_items(report.format, report.items + items, jev_note=report.jev_note)
