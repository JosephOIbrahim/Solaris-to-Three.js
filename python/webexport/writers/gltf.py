"""glTF writer: one .glb with a JSON chunk and a BIN chunk, packed with stdlib array/struct.

Blueprint 4.4, mission M7, and the route chosen in docs/decisions/0001-gltf-writer.md: pure
Python from pxr, no glTF library, no numpy.

What it writes: meshes (quads/ngons triangulated, concave ones too, one primitive per material, purpose
default and render, authored normals and UVs, leftHanded winding correction), one mesh shared by every
instance of a USD prototype, stage upAxis/metersPerUnit normalization, UsdPreviewSurface and MaterialX to
pbrMetallicRoughness, colour, normal, roughness, metallic, occlusion and emissive maps as PNG or JPEG, all
cameras, KHR_lights_punctual for sphere/distant/cylinder lights, rect lights and the dome as node extras
for the three.js page written beside the .glb (page.py), EXT_mesh_gpu_instancing for PointInstancers
(multi-prototype with orientations/scales), KHR_materials_variants (session-layer safe), and baked
node transform animations. The seven /WebSettings values travel in `extras`.

validate_glb() re-opens what was written and checks the container structurally; the M7 unit test
and ExportResult.validated both use it. What was drawn and what was written are compared at the end
(profiles/shared.py settle), so a mesh or a material input that went missing is in the report.
"""
from __future__ import annotations

import array
import functools
import itertools
import json
import math
import shutil
import struct
import sys
from pathlib import Path
from urllib.parse import quote

from pxr import Gf, Usd, UsdGeom

from .. import images
from ..lights import (AREA, DOMES, PUNCTUAL, area_light, casts_shadow, is_light, link_queries, punctual_intensity,
                      read_light, sky_image, sky_rotation)
from ..meshes import (bound_material, display_color, instance_groups, is_visible, material_parts, mean_depth,
                      prototype_paths, prototype_prims, prototype_xform, select_faces,
                      stage_time, stage_time_code, triangulate_corners, under)
from ..profiles.shared import Ledger, settle
from ..progress import finish_first, tick
from ..report import LossReport
from ..surfaces import IMAGE_TYPES, MapRef, Surface, attr_value, gltf_maps, losses, read_look, usable_as_is
from .base import ExportResult
from .page import page_title, write_page

FORMAT = "gltf"
COMPONENT = {"float": 5126, "uint": 5125}
COMPONENT_WIDTH = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
INDEX_STRUCT_FMT = {5121: "B", 5123: "H", 5125: "I"}
ARITY = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
WRAP = {"repeat": 10497, "clamp": 33071, "mirror": 33648}
_OPTIONAL_TOP_ARRAYS = (
    "extensionsUsed", "extensionsRequired", "nodes", "meshes", "materials",
    "cameras", "images", "textures", "samplers", "accessors", "bufferViews",
    "animations",
)


class _Glb:
    """Builds the two chunks. Nothing here knows about USD."""

    def __init__(self):
        self.bin = bytearray()
        self.doc = {
            "asset": {"version": "2.0", "generator": "webexport"},
            "extensionsUsed": [], "scene": 0, "scenes": [{"nodes": [], "extras": {}}],
            "nodes": [], "meshes": [], "materials": [], "cameras": [], "images": [],
            "textures": [], "samplers": [], "accessors": [], "bufferViews": [], "buffers": [],
            "animations": [],
        }
        self._materials: dict[str, int] = {}
        self._images: dict[tuple, int] = {}
        self._textures: dict[tuple, int] = {}
        self.variants: list[str] = []  # KHR_materials_variants names, in the order they are met
        self.selected: list[str] = []  # the ones the stage was saved with
        self.metres = 1.0  # per stage unit

    def view(self, data: bytes, target: int | None = None) -> int:
        while len(self.bin) % 4:
            self.bin.append(0)
        offset = len(self.bin)
        self.bin += data
        view = {"buffer": 0, "byteOffset": offset, "byteLength": len(data)}
        if target is not None:
            view["target"] = target
        self.doc["bufferViews"].append(view)
        return len(self.doc["bufferViews"]) - 1

    def accessor(self, values, kind: str, gtype: str, minmax: bool = False,
                 target: int | None = 34962) -> int:
        fmt = {"float": "f", "uint": "I"}[kind]
        arr = array.array(fmt)
        if gtype == "SCALAR":
            arr.extend(values)
        else:
            arr.extend(itertools.chain.from_iterable(values))
        if sys.byteorder != "little":
            arr.byteswap()
        data = arr.tobytes()
        accessor = {"bufferView": self.view(data, target), "componentType": COMPONENT[kind],
                    "count": len(values), "type": gtype}
        if minmax and values:
            cast = float if kind == "float" else int
            if gtype == "SCALAR":  # animation times: plain floats, min/max are required by the spec
                accessor["min"], accessor["max"] = [cast(min(values))], [cast(max(values))]
            else:
                arity = ARITY[gtype]
                columns = [[v[i] for v in values] for i in range(arity)]
                accessor["min"] = [cast(min(column)) for column in columns]
                accessor["max"] = [cast(max(column)) for column in columns]
        self.doc["accessors"].append(accessor)
        return len(self.doc["accessors"]) - 1

    def node(self, **fields) -> int:
        self.doc["nodes"].append(fields)
        self.doc["scenes"][0]["nodes"].append(len(self.doc["nodes"]) - 1)
        return len(self.doc["nodes"]) - 1

    def extension(self, name: str) -> None:
        if name not in self.doc["extensionsUsed"]:
            self.doc["extensionsUsed"].append(name)

    def texture(self, key: tuple, name: str, mime: str, wrap: tuple[str, str], read) -> dict:
        """A textureInfo. One image per file and one texture per (image, wrap); read() gives the bytes."""
        if key not in self._images:
            view = self.view(read(), target=None)
            self.doc["images"].append({"mimeType": mime, "bufferView": view, "name": name})
            self._images[key] = len(self.doc["images"]) - 1
        wanted = (self._images[key], wrap)
        if wanted not in self._textures:
            sampler = {"magFilter": 9729, "minFilter": 9987, "wrapS": WRAP[wrap[0]], "wrapT": WRAP[wrap[1]]}
            if sampler not in self.doc["samplers"]:
                self.doc["samplers"].append(sampler)
            self.doc["textures"].append({"sampler": self.doc["samplers"].index(sampler), "source": wanted[0]})
            self._textures[wanted] = len(self.doc["textures"]) - 1
        return {"index": self._textures[wanted]}

    def image(self, ref: MapRef) -> dict:
        path = Path(ref.path)
        return self.texture((str(path.resolve()),), path.name, IMAGE_TYPES[path.suffix.lower()], ref.wrap,
                            path.read_bytes)

    def material(self, material, label: str, look: Surface, tag: str = "", double_sided: bool = False,
                 thickness: float = 0.0) -> int:
        key = ((str(material.GetPath()) if material else f"default:{label}")
               + (f"|{tag}" if tag else "")
               + ("|ds" if double_sided else ""))
        if look.transmission > 0.0 and not look.thin:  # glass is as thick as the shape it is on
            thickness = float(f"{thickness:.4g}")
            key += f"|{thickness}"
        else:
            thickness = 0.0
        if key in self._materials:
            return self._materials[key]
        maps, _ = gltf_maps(look)
        # A connected input replaces its fallback value in USD, so a map is never tinted by it.
        base = look.tint if "color" in maps else look.base
        opacity = 1.0 if "opacity" in maps else look.opacity
        rough, metal = maps.get("rough"), maps.get("metal")
        pbr: dict = {"baseColorFactor": [*base, opacity],
                     "metallicFactor": 1.0 if metal else look.metal,
                     "roughnessFactor": 1.0 if rough else look.rough}
        if "color" in maps:
            pbr["baseColorTexture"] = self.image(maps["color"])
        if rough or metal:
            if usable_as_is(look, rough, metal):
                pbr["metallicRoughnessTexture"] = self.image(rough)
            else:
                pair = [(ref.path, ref.channel) if ref else None for ref in (rough, metal)]
                pbr["metallicRoughnessTexture"] = self.texture(
                    ("packed", str(pair)), "roughness_metallic.png", "image/png", (rough or metal).wrap,
                    lambda: images.pack_roughness_metallic(*pair))
        entry: dict = {"name": label, "pbrMetallicRoughness": pbr}
        if "normal" in maps:
            entry["normalTexture"] = self.image(maps["normal"])
        if "occlusion" in maps:
            entry["occlusionTexture"] = self.image(maps["occlusion"])
        if look.threshold > 0.0:
            entry["alphaMode"] = "MASK"
            entry["alphaCutoff"] = look.threshold
        elif opacity < 1.0 - 1e-6 or "opacity" in maps:
            entry["alphaMode"] = "BLEND"
        peak = max(look.emissive)
        if peak > 1e-6:
            entry["emissiveFactor"] = [c / max(1.0, peak) for c in look.emissive]
            if "emissive" in maps:
                entry["emissiveTexture"] = self.image(maps["emissive"])
            if peak > 1.0:
                entry["extensions"] = {"KHR_materials_emissive_strength": {"emissiveStrength": peak}}
        entry.setdefault("extensions", {}).update(self.physical(look, thickness))
        for name in entry["extensions"]:
            self.extension(name)
        if not entry["extensions"]:
            del entry["extensions"]
        if double_sided:
            entry["doubleSided"] = True
        self.doc["materials"].append(entry)
        self._materials[key] = len(self.doc["materials"]) - 1
        return self._materials[key]

    def physical(self, look: Surface, thickness: float) -> dict:
        """The KHR_materials extensions a look needs, and no others."""
        out: dict = {}
        if abs(look.ior - 1.5) > 1e-6:
            out["KHR_materials_ior"] = {"ior": look.ior}
        if look.specular != 1.0 or look.specular_color != (1.0, 1.0, 1.0):
            out["KHR_materials_specular"] = {"specularFactor": look.specular,
                                             "specularColorFactor": list(look.specular_color)}
        if look.transmission > 0.0:
            out["KHR_materials_transmission"] = {"transmissionFactor": look.transmission}
            volume: dict = {"thicknessFactor": thickness}
            if look.fade_distance > 0.0:  # world space, so in metres; the thickness is in the mesh's own units
                volume.update(attenuationDistance=look.fade_distance * self.metres, attenuationColor=list(look.fade_color))
            if thickness > 0.0:
                out["KHR_materials_volume"] = volume
        if look.coat > 0.0:
            out["KHR_materials_clearcoat"] = {"clearcoatFactor": look.coat, "clearcoatRoughnessFactor": look.coat_rough}
        if max(look.sheen_color) > 0.0:
            out["KHR_materials_sheen"] = {"sheenColorFactor": list(look.sheen_color),
                                          "sheenRoughnessFactor": look.sheen_rough}
        if look.film > 0.0:
            out["KHR_materials_iridescence"] = {"iridescenceFactor": look.film, "iridescenceIor": look.film_ior,
                                                "iridescenceThicknessMaximum": look.film_thickness}
        if look.diffuse_rough > 0.0:
            out["KHR_materials_diffuse_roughness"] = {"diffuseRoughnessFactor": look.diffuse_rough}
        return out

    def encode(self) -> bytes:
        doc = dict(self.doc)
        if len(self.bin) > 0:
            doc["buffers"] = [{"byteLength": len(self.bin)}]
        else:
            doc.pop("buffers", None)
        for key in _OPTIONAL_TOP_ARRAYS:
            if not doc.get(key):
                doc.pop(key, None)
        scenes = []
        for scene in doc.get("scenes", []):
            s = dict(scene)
            if not s.get("nodes"):
                s.pop("nodes", None)
            scenes.append(s)
        if scenes:
            doc["scenes"] = scenes
        chunk = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
        chunk += b" " * ((4 - len(chunk) % 4) % 4)
        if len(self.bin) > 0:
            body = bytes(self.bin) + b"\0" * ((4 - len(self.bin) % 4) % 4)
            total = 12 + 8 + len(chunk) + 8 + len(body)
            return (b"glTF" + struct.pack("<II", 2, total)
                    + struct.pack("<I4s", len(chunk), b"JSON") + chunk
                    + struct.pack("<I4s", len(body), b"BIN\0") + body)
        total = 12 + 8 + len(chunk)
        return (b"glTF" + struct.pack("<II", 2, total)
                + struct.pack("<I4s", len(chunk), b"JSON") + chunk)


def _material_sets_above(prim, inv) -> list:
    sets = [v for v in inv.variant_sets if v.kind == "material"] if inv is not None else []
    return [v for v in sets if under(prim, {v.prim_path})]


def _variant_mappings(glb: _Glb, prim, inv, ledger: Ledger, double_sided: bool = False,
                      depth=lambda: 0.0) -> list[dict]:
    """One mapping per option of every material variant set above this mesh or face subset.

    Selections are evaluated strictly inside stage.GetSessionLayer() so the caller's root layer
    is never dirtied, and session-layer state is cleanly restored afterward.
    """
    sets = _material_sets_above(prim, inv)
    if not sets:
        return []
    use_namespace = sum(v.kind == "material" for v in inv.variant_sets) > 1
    mappings: list[dict] = []
    mapped_variants: set[int] = set()
    stage = prim.GetStage()
    session_layer = stage.GetSessionLayer()
    tc = Usd.TimeCode(stage_time(prim))
    with Usd.EditContext(stage, session_layer):
        for fact in sets:
            owner = stage.GetPrimAtPath(fact.prim_path)
            if not owner:
                continue
            vset = owner.GetVariantSets().GetVariantSet(fact.set_name)
            spec = session_layer.GetPrimAtPath(owner.GetPath())
            prev_session = (spec.variantSelections[fact.set_name]
                            if (spec and fact.set_name in spec.variantSelections) else None)
            selected = vset.GetVariantSelection()
            looks = []
            try:
                for option in fact.options:  # read every look before writing any of them
                    vset.SetVariantSelection(option)
                    bound = bound_material(prim)
                    look = read_look(bound, tc)
                    ledger.material(bound, losses(look, FORMAT))
                    looks.append((option, bound, look))
            finally:
                if prev_session is not None:
                    vset.SetVariantSelection(prev_session)
                else:
                    vset.ClearVariantSelection()
            if len({look[2].look() for look in looks}) == 1:
                continue  # this prim looks the same in every variant: nothing to map
            for option, bound, look in looks:
                vname = f"{fact.set_name}:{option}" if use_namespace else option
                if vname not in glb.variants:
                    glb.variants.append(vname)
                if option == selected and vname not in glb.selected:
                    glb.selected.append(vname)
                v_idx = glb.variants.index(vname)
                if v_idx in mapped_variants:
                    continue
                mapped_variants.add(v_idx)
                index = glb.material(bound, prim.GetName(), look, tag=f"{fact.set_name}={option}",
                                     double_sided=double_sided, thickness=depth() if look.transmission else 0.0)
                mappings.append({"material": index, "variants": [v_idx]})
    return mappings


def _trs(prim, time: float) -> dict:
    """Translation, rotation (x, y, z, w) and scale from a prim's local-to-world at one time."""
    return _trs_of(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode(time)))


def _trs_of(matrix: Gf.Matrix4d) -> dict:
    """The same, from a matrix.

    USD Gf.Matrix4d uses row-vector convention (v' = v * S * R * T), so basis scale lengths live
    in the matrix ROWS, not columns. Negative determinant is absorbed into sx so R stays in SO(3).
    """
    translation = matrix.ExtractTranslation()
    row0, row1, row2 = matrix.GetRow(0), matrix.GetRow(1), matrix.GetRow(2)
    r0 = Gf.Vec3d(row0[0], row0[1], row0[2])
    r1 = Gf.Vec3d(row1[0], row1[1], row1[2])
    r2 = Gf.Vec3d(row2[0], row2[1], row2[2])
    sx, sy, sz = r0.GetLength(), r1.GetLength(), r2.GetLength()
    if matrix.GetDeterminant3() < 0.0:
        sx = -sx
    eps = 1e-12
    nz = (abs(sx) > eps, abs(sy) > eps, abs(sz) > eps)
    quat = Gf.Quatd(1.0, 0.0, 0.0, 0.0)
    if all(nz):
        u0, u1, u2 = r0 / sx, r1 / sy, r2 / sz
        rot_mat = Gf.Matrix4d(
            u0[0], u0[1], u0[2], 0.0,
            u1[0], u1[1], u1[2], 0.0,
            u2[0], u2[1], u2[2], 0.0,
            0.0, 0.0, 0.0, 1.0,
        )
        rot_mat.Orthonormalize(False)
        quat = rot_mat.ExtractRotationQuat().GetNormalized()
    elif sum(nz) == 2:
        u0 = (r0 / sx) if nz[0] else None
        u1 = (r1 / sy) if nz[1] else None
        u2 = (r2 / sz) if nz[2] else None
        valid = True
        if u0 is None:
            cross = u1.GetCross(u2)
            valid = cross.GetLength() > eps
            u0 = cross.GetNormalized() if valid else Gf.Vec3d(1, 0, 0)
        elif u1 is None:
            cross = u2.GetCross(u0)
            valid = cross.GetLength() > eps
            u1 = cross.GetNormalized() if valid else Gf.Vec3d(0, 1, 0)
        else:
            cross = u0.GetCross(u1)
            valid = cross.GetLength() > eps
            u2 = cross.GetNormalized() if valid else Gf.Vec3d(0, 0, 1)
        if valid:
            rot_mat = Gf.Matrix4d(
                u0[0], u0[1], u0[2], 0.0,
                u1[0], u1[1], u1[2], 0.0,
                u2[0], u2[1], u2[2], 0.0,
                0.0, 0.0, 0.0, 1.0,
            )
            rot_mat.Orthonormalize(False)
            quat = rot_mat.ExtractRotationQuat().GetNormalized()
    imag = quat.GetImaginary()
    return {"translation": [float(translation[0]), float(translation[1]), float(translation[2])],
            "rotation": [float(imag[0]), float(imag[1]), float(imag[2]), float(quat.GetReal())],
            "scale": [float(sx), float(sy), float(sz)]}


def _same(a: dict, b: dict, eps: float = 1e-6) -> bool:
    for key in a:
        va, vb = a[key], b[key]
        if key == "rotation":
            pos = all(abs(x - y) <= eps for x, y in zip(va, vb))
            neg = all(abs(x + y) <= eps for x, y in zip(va, vb))
            if not (pos or neg):
                return False
        elif not all(abs(x - y) <= eps for x, y in zip(va, vb)):
            return False
    return True


def _holds(trs: dict, matrix: Gf.Matrix4d) -> bool:
    """True when translation, rotation and scale rebuild the matrix, so nothing is sheared."""
    x, y, z, w = trs["rotation"]
    turn = Gf.Matrix3d(Gf.Quatd(w, x, y, z))
    size = max(1e-12, max(abs(v) for v in trs["scale"]))
    return all(abs(turn[r][c] * trs["scale"][r] - matrix[r][c]) <= 1e-5 * size for r in range(3) for c in range(3))


def _node_fields(trs: dict) -> dict:
    """Only the channels that are not identity, so a static node stays small."""
    fields = {}
    if any(abs(v) > 1e-9 for v in trs["translation"]):
        fields["translation"] = trs["translation"]
    rot = trs["rotation"]
    if abs(abs(rot[3]) - 1.0) > 1e-9 or any(abs(v) > 1e-9 for v in rot[:3]):
        fields["rotation"] = rot
    if any(abs(v - 1.0) > 1e-9 for v in trs["scale"]):
        fields["scale"] = trs["scale"]
    return fields


def _animated(prim, span) -> bool:
    """True when the prim's local-to-world differs across span, the inventory's time range."""
    if span is None or span[1] <= span[0]:
        return False
    start, end = span
    probes = [_trs(prim, start + (end - start) * f) for f in (0.0, 0.25, 0.5, 0.75, 1.0)]
    return any(not _same(probes[0], p) for p in probes[1:])


def _each_once(convert, resolved):
    """convert(index) for every corner, worked out once per value: a value is shared by about six corners."""
    known: dict = {}
    out = []
    for idx in resolved:
        value = known.get(idx)
        if value is None:
            value = known[idx] = convert(idx)
        out.append(value)
    return out


def stage_metres(stage) -> float:
    """Metres per unit. A stage that states none is taken as metres."""
    return float(UsdGeom.GetStageMetersPerUnit(stage)) if stage.HasAuthoredMetadata("metersPerUnit") else 1.0


def expand_vertices(points, normals, uvs, indices):
    """Make POSITION, NORMAL and TEXCOORD_0 parallel arrays, indexed by the same indices.

    A normal and a UV are tuples, so a corner's key needs no copy of them.
    """
    seen = {}
    positions, out_normals, out_uvs, out_indices = [], [], [], []
    nothing = itertools.repeat(None)
    for point_index, normal, uv in zip(indices, normals or nothing, uvs or nothing):
        key = (point_index, normal, uv)
        vertex = seen.get(key)
        if vertex is None:
            vertex = len(positions)
            seen[key] = vertex
            p = points[point_index]
            positions.append([float(p[0]), float(p[1]), float(p[2])])
            if normal is not None:
                out_normals.append(normal)
            if uv is not None:
                out_uvs.append(uv)
        out_indices.append(vertex)
    return positions, out_normals, out_uvs, out_indices


def _resolve_corner_indices(interp: str, val_count: int, pv_indices,
                            tri_points: list[int], tri_corners: list[int],
                            tri_faces: list[int], point_count: int) -> list[int]:
    """Map each triangle vertex corner to its index in `values` given USD interpolation."""
    has_idx = pv_indices is not None and len(pv_indices) > 0
    if interp == UsdGeom.Tokens.constant:
        base = int(pv_indices[0]) if has_idx else 0
        return [base] * len(tri_points)
    if interp == UsdGeom.Tokens.uniform:
        if has_idx:
            return [int(pv_indices[f]) if f < len(pv_indices) else 0 for f in tri_faces]
        return list(tri_faces)
    if interp in (UsdGeom.Tokens.vertex, UsdGeom.Tokens.varying):
        if has_idx:
            return [int(pv_indices[p]) if p < len(pv_indices) else 0 for p in tri_points]
        return list(tri_points)
    if has_idx:
        return [int(pv_indices[c]) if c < len(pv_indices) else 0 for c in tri_corners]
    if tri_corners and max(tri_corners) >= val_count and val_count == point_count:
        return list(tri_points)
    return list(tri_corners)


def _uvs(prim, tri_points: list[int], tri_corners: list[int], tri_faces: list[int],
         point_count: int, time: float, uv_name: str | None = None):
    """One UV per triangle corner, respecting primvar interpolation and indexing."""
    api = UsdGeom.PrimvarsAPI(prim)
    names = ([uv_name] if uv_name else []) + [n for n in ("st", "uv", "uv0", "map1") if n != uv_name]
    primvar = None
    for name in names:
        candidate = api.GetPrimvar(name)
        if candidate and candidate.HasValue():
            primvar = candidate
            break
    if primvar is None:
        return None
    tc = Usd.TimeCode(time)
    values = attr_value(primvar.GetAttr(), tc)
    if not values:
        return None
    pv_indices = attr_value(primvar.GetIndicesAttr(), tc) if primvar.IsIndexed() else None
    interp = primvar.GetInterpolation()
    resolved = _resolve_corner_indices(
        interp, len(values), pv_indices, tri_points, tri_corners, tri_faces, point_count
    )
    val_count = len(values)

    def one(idx):
        if not 0 <= idx < val_count:
            return (0.0, 0.0)
        v = values[idx]
        return (float(v[0]), 1.0 - float(v[1]))
    return _each_once(one, resolved)


def _normals(local, indices):
    out = []
    for i in range(0, len(indices), 3):
        a, b, c = (local[indices[i + k]] for k in range(3))
        cross = (b - a).GetCross(c - a)
        n = cross.GetNormalized() if cross.GetLength() else Gf.Vec3d(0, 1, 0)
        out += [(float(n[0]), float(n[1]), float(n[2]))] * 3
    return out


def _read_normals(mesh: UsdGeom.Mesh, local, tri_points: list[int], tri_corners: list[int],
                  tri_faces: list[int], time: float, flip: bool = False,
                  normal_xform: Gf.Matrix4d | None = None):
    """Read authored normals (primvars:normals or mesh.GetNormalsAttr()), else flat face normals."""
    tc = Usd.TimeCode(time)
    values = None
    pv_indices = None
    interp = None

    pv = UsdGeom.PrimvarsAPI(mesh.GetPrim()).GetPrimvar("normals")
    if pv and pv.HasAuthoredValue():
        values = attr_value(pv.GetAttr(), tc)
        if values:
            interp = pv.GetInterpolation()
            if pv.IsIndexed():
                pv_indices = attr_value(pv.GetIndicesAttr(), tc)

    if not values:
        attr = mesh.GetNormalsAttr()
        if attr and attr.HasAuthoredValue():
            values = attr_value(attr, tc)
            interp = mesh.GetNormalsInterpolation()

    if not values:
        return _normals(local, tri_points)

    resolved = _resolve_corner_indices(
        interp or UsdGeom.Tokens.faceVarying, len(values), pv_indices,
        tri_points, tri_corners, tri_faces, len(local)
    )
    val_count = len(values)
    sign = -1.0 if flip else 1.0

    def one(idx):
        if not 0 <= idx < val_count:
            return (0.0, 1.0, 0.0)
        v = values[idx]
        vec = Gf.Vec3d(float(v[0]), float(v[1]), float(v[2]))
        if normal_xform is not None:
            vec = normal_xform.TransformDir(vec)
        length = vec.GetLength()
        if length <= 1e-12:
            return (0.0, 1.0, 0.0)
        vec = (vec / length) * sign
        return (float(vec[0]), float(vec[1]), float(vec[2]))
    return _each_once(one, resolved)


def _inside_out(points, normals, tri_points, probes: int = 400) -> bool:
    """True when the faces wind against the authored normals.

    Karma shades by the normals and draws both sides, so nobody notices there. A browser skips
    faces that wind away from it, and would show the far wall of the object from the inside.
    """
    against = asked = 0
    step = 3 * max(1, len(tri_points) // (3 * probes))
    for i in range(0, len(tri_points), step):
        a, b, c = (points[p] for p in tri_points[i:i + 3])
        side = Gf.Dot((b - a).GetCross(c - a), Gf.Vec3d(*normals[i]))
        if side:
            asked += 1
            against += side < 0.0
    return against * 2 > asked


def validate_glb(path: Path) -> tuple[bool, list[str]]:
    """Structural glTF 2.0 / GLB validation: container, spec minItems, accessors, images, extensions."""
    problems: list[str] = []
    raw = Path(path).read_bytes()
    if len(raw) < 20:
        return False, ["file is shorter than a glTF header"]
    magic, version, total = struct.unpack("<4sII", raw[:12])
    if magic != b"glTF":
        problems.append("not a glTF file: bad magic")
    if version != 2:
        problems.append(f"glTF version {version}, expected 2")
    if total != len(raw):
        problems.append(f"header length {total} does not match the file size {len(raw)}")
    json_len, json_type = struct.unpack("<I4s", raw[12:20])
    if json_type != b"JSON":
        problems.append("first chunk is not JSON")
    if json_len % 4:
        problems.append(f"JSON chunk length {json_len} is not 4-byte aligned")
    try:
        doc = json.loads(raw[20:20 + json_len].decode("utf-8"))
    except Exception as exc:  # a broken chunk is the failure this function exists to catch
        return False, problems + [f"JSON chunk does not parse: {exc}"]

    for key in (*_OPTIONAL_TOP_ARRAYS, "scenes", "buffers"):
        if key in doc and isinstance(doc[key], list) and len(doc[key]) == 0:
            problems.append(f"top-level '{key}' array is empty (violates glTF 2.0 minItems: 1)")
    for s_idx, scene in enumerate(doc.get("scenes", [])):
        if "nodes" in scene and len(scene["nodes"]) == 0:
            problems.append(f"scene {s_idx} has an empty 'nodes' array")

    bin_offset = 20 + json_len
    bin_data_start = None
    if bin_offset < len(raw):
        try:
            bin_len, bin_type = struct.unpack("<I4s", raw[bin_offset:bin_offset + 8])
            if bin_type != b"BIN\0":
                problems.append("second chunk is not BIN")
            if bin_len % 4:
                problems.append(f"BIN chunk length {bin_len} is not 4-byte aligned")
            if bin_offset + 8 + bin_len != len(raw):
                problems.append("BIN chunk length does not match remaining file bytes")
            if doc.get("buffers"):
                buf_len = doc["buffers"][0].get("byteLength", 0)
                if buf_len <= 0:
                    problems.append("buffer byteLength must be > 0")
                if buf_len > bin_len:
                    problems.append("buffer byteLength is longer than the BIN chunk")
            bin_data_start = bin_offset + 8
        except struct.error:
            problems.append("truncated BIN chunk header")
    elif doc.get("buffers"):
        problems.append("no BIN chunk")

    views = doc.get("bufferViews", [])
    accessors = doc.get("accessors", [])
    for i, accessor in enumerate(accessors):
        bv_idx = accessor.get("bufferView")
        if bv_idx is None:
            continue
        view = views[bv_idx] if 0 <= bv_idx < len(views) else None
        if view is None:
            problems.append(f"accessor {i} points at a missing bufferView")
            continue
        width = COMPONENT_WIDTH.get(accessor.get("componentType"))
        if width is None:
            problems.append(f"accessor {i} has unknown componentType {accessor.get('componentType')}")
            continue
        arity = ARITY.get(accessor.get("type"))
        if arity is None:
            problems.append(f"accessor {i} has unknown type {accessor.get('type')}")
            continue
        acc_offset = accessor.get("byteOffset", 0)
        count = accessor["count"]
        stride = view.get("byteStride")
        need = (acc_offset + stride * (count - 1) + arity * width) if (stride and count > 0) else (
            acc_offset + count * arity * width)
        if need > view["byteLength"]:
            problems.append(f"accessor {i} needs {need} bytes, its view has {view['byteLength']}")

    for m, mesh in enumerate(doc.get("meshes", [])):
        for pr, primitive in enumerate(mesh.get("primitives", [])):
            attrs = primitive.get("attributes", {})
            counts = {name: accessors[idx]["count"] for name, idx in attrs.items()}
            if len(set(counts.values())) > 1:
                problems.append(f"mesh {m} primitive {pr}: attribute counts disagree ({counts}); "
                                "they must be parallel arrays indexed by the same indices")
            if counts and primitive.get("indices") is not None:
                idx_accessor = accessors[primitive["indices"]]
                allowed = next(iter(counts.values()))
                view = views[idx_accessor["bufferView"]]
                ctype = idx_accessor["componentType"]
                width = COMPONENT_WIDTH.get(ctype, 4)
                fmt_ch = INDEX_STRUCT_FMT.get(ctype)
                count = idx_accessor["count"]
                if bin_data_start is not None and fmt_ch is not None:
                    start = bin_data_start + view.get("byteOffset", 0) + idx_accessor.get("byteOffset", 0)
                    if start + count * width <= len(raw):
                        data = raw[start:start + count * width]
                        if max(struct.unpack("<%d%s" % (count, fmt_ch), data), default=0) >= allowed:
                            problems.append(f"mesh {m} primitive {pr}: an index exceeds the {allowed} vertices")
                if primitive.get("mode", 4) == 4 and count % 3:
                    problems.append(f"mesh {m} primitive {pr}: {count} indices is not a multiple of 3 (mode 4)")

    for i, image in enumerate(doc.get("images", [])):
        if "bufferView" in image:
            bv_idx = image["bufferView"]
            if bv_idx < 0 or bv_idx >= len(views):
                problems.append(f"image {i} points at a missing bufferView")
            elif "target" in views[bv_idx]:
                problems.append(f"image {i} bufferView {bv_idx} must not set 'target'")
        elif not image.get("uri"):
            problems.append(f"image {i} has neither a bufferView nor a uri")

    for i, texture in enumerate(doc.get("textures", [])):
        if texture.get("source", 0) >= len(doc.get("images", [])):
            problems.append(f"texture {i} points at a missing image")
        if "sampler" in texture and texture["sampler"] >= len(doc.get("samplers", [])):
            problems.append(f"texture {i} points at a missing sampler")

    for a, animation in enumerate(doc.get("animations", [])):
        channels = animation.get("channels", [])
        samplers = animation.get("samplers", [])
        if not channels:
            problems.append(f"animation {a} has no channels")
        if not samplers:
            problems.append(f"animation {a} has no samplers")
        for c, channel in enumerate(channels):
            sampler = samplers[channel["sampler"]] if channel.get("sampler", 99) < len(samplers) else None
            if sampler is None:
                problems.append(f"animation {a} channel {c} points at a missing sampler")
                continue
            if sampler["input"] >= len(accessors):
                problems.append(f"animation {a} channel {c} has a missing input accessor")
            if sampler["output"] >= len(accessors):
                problems.append(f"animation {a} channel {c} has a missing output accessor")
            if channel.get("target", {}).get("node", 0) >= len(doc.get("nodes", [])):
                problems.append(f"animation {a} channel {c} targets a missing node")
        for s, sampler in enumerate(samplers):
            if sampler["input"] >= len(accessors) or sampler["output"] >= len(accessors):
                continue
            inputs = accessors[sampler["input"]]
            outputs = accessors[sampler["output"]]
            if inputs["count"] != outputs["count"]:
                problems.append(f"animation {a} sampler {s}: {inputs['count']} times, {outputs['count']} values")
            if "min" not in inputs or "max" not in inputs:
                problems.append(f"animation {a} sampler {s}: input accessor has no min/max")
            for role, acc in (("input", inputs), ("output", outputs)):
                bv_idx = acc.get("bufferView")
                if bv_idx is not None and 0 <= bv_idx < len(views) and "target" in views[bv_idx]:
                    problems.append(
                        f"animation {a} sampler {s} {role} bufferView {bv_idx} must not set 'target'"
                    )

    declared = doc.get("extensions", {}).get("KHR_materials_variants", {}).get("variants", [])
    if "KHR_materials_variants" in doc.get("extensionsUsed", []):
        if not declared:
            problems.append("KHR_materials_variants is used but declares no variants")
        for m, mesh in enumerate(doc.get("meshes", [])):
            for pr, primitive in enumerate(mesh.get("primitives", [])):
                ext = primitive.get("extensions", {}).get("KHR_materials_variants")
                if ext is None:
                    continue
                mappings = ext.get("mappings", [])
                if not mappings:
                    problems.append(f"mesh {m} primitive {pr} has empty KHR_materials_variants mappings")
                seen: set[int] = set()
                for mapping in mappings:
                    mat_idx = mapping.get("material", -1)
                    if mat_idx < 0 or mat_idx >= len(doc.get("materials", [])):
                        problems.append(f"mesh {m} primitive {pr} maps to a missing material")
                    m_variants = mapping.get("variants", [])
                    if not m_variants:
                        problems.append(f"mesh {m} primitive {pr} has a variant mapping with no variants")
                    for variant in m_variants:
                        if variant < 0 or variant >= len(declared):
                            problems.append(
                                f"mesh {m} primitive {pr} maps to variant {variant}, only {len(declared)} declared"
                            )
                        elif variant in seen:
                            problems.append(f"mesh {m} primitive {pr} maps variant {variant} more than once")
                        seen.add(variant)
    return not problems, problems


class GltfWriter:
    name = FORMAT

    def __init__(self, report: LossReport, root: str | None = None):
        self.report = report
        self.root = root  # the root layer identifier the report was built from

    def entry_file(self, stage: Usd.Stage, out_dir: Path) -> Path:
        name = stage.GetDefaultPrim().GetName() if stage.GetDefaultPrim() else "stage"
        return Path(out_dir) / f"{name}.glb"

    def write(self, stage: Usd.Stage, inv, out_dir: Path, settings) -> ExportResult:
        if self.report is None:
            raise ValueError("the glTF writer needs its report first (principle 1)")
        if self.root is not None and self.root != stage.GetRootLayer().identifier:
            raise ValueError(f"this report was built for {self.root}, not {stage.GetRootLayer().identifier}")
        if any(item.severity == "blocks" for item in self.report.items):
            entry = self.entry_file(stage, out_dir)
            return ExportResult(FORMAT, entry, [], 0, self.report, False)

        self.inv = inv
        self.ledger = Ledger()
        self.links = link_queries(stage, inv.lights)
        self._shared: dict[tuple, int] = {}  # one glTF mesh per instanced USD mesh and look
        glb = _Glb()
        glb.metres = stage_metres(stage)
        glb.doc["scenes"][0]["extras"] = _settings_extras(settings)

        protos = prototype_paths(stage)
        cameras = []
        lights = []
        for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
            tick()
            if prim.IsA(UsdGeom.Mesh):
                if UsdGeom.Imageable(prim).ComputePurpose() in ("default", "render") and not under(prim, protos):
                    self._mesh(glb, prim)
            elif prim.IsA(UsdGeom.PointInstancer):
                if not under(prim, protos):
                    self._instancer(glb, prim)
            elif prim.IsA(UsdGeom.Camera):
                cameras.append(prim)
            elif is_light(prim):
                lights.append(prim)

        want_cam = getattr(settings, "camera", None) if settings is not None else None
        if want_cam:
            cameras.sort(key=lambda c: 0 if str(c.GetPath()) == want_cam else 1)
        for cam in cameras:
            self._camera(glb, cam)
        with finish_first():  # from here on it writes: a stop before this leaves the folder as it was
            return self._save(glb, stage, inv, out_dir, settings, lights)

    def _save(self, glb: _Glb, stage: Usd.Stage, inv, out_dir: Path, settings, lights) -> ExportResult:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        entry = self.entry_file(stage, out_dir)
        self._sky: Path | None = None
        self._has_dome = False
        for light in lights:
            self._light(glb, light, entry)

        # M7: normalize stage upAxis (Z-up -> Y-up) and metersPerUnit (!= 1.0) in one root node.
        up_axis = UsdGeom.GetStageUpAxis(stage)
        mpu = stage_metres(stage)
        need_up = up_axis == UsdGeom.Tokens.z
        need_scale = abs(mpu - 1.0) > 1e-6
        if (need_up or need_scale) and glb.doc["scenes"][0]["nodes"]:
            children = list(glb.doc["scenes"][0]["nodes"])
            root_fields: dict = {"name": "__usd_stage_root__", "children": children}
            if need_up:
                half = math.sqrt(0.5)
                root_fields["rotation"] = [-half, 0.0, 0.0, half]
            if need_scale:
                root_fields["scale"] = [mpu, mpu, mpu]
            glb.doc["nodes"].append(root_fields)
            glb.doc["scenes"][0]["nodes"] = [len(glb.doc["nodes"]) - 1]

        if glb.variants:  # KHR_materials_variants: every look, and the player picks one
            glb.extension("KHR_materials_variants")
            glb.doc.setdefault("extensions", {}).setdefault(
                "KHR_materials_variants", {})["variants"] = [{"name": n} for n in glb.variants]
            glb.doc["scenes"][0]["extras"].setdefault("web", {})["looks"] = glb.selected
        data = glb.encode()
        entry.write_bytes(data)
        try:
            ok, problems = validate_glb(entry)
        except Exception as exc:  # a file that cannot be read is not a validated file
            ok, problems = False, [str(exc)]
        if not ok:
            raise RuntimeError("the .glb failed its own structural validation: " + "; ".join(problems))
        report = settle(self.report, self.ledger, stage, inv, FORMAT, stage_time_code(stage))
        files = [entry, *([self._sky] if self._sky else []),
                 *write_page(entry, page_title(getattr(settings, "title", "")) or entry.stem)]
        return ExportResult(FORMAT, entry, files, sum(f.stat().st_size for f in files), report, ok)

    # -- prims -----------------------------------------------------------------------
    def _build_primitives(self, glb: _Glb, prim, time: float,
                          point_xform: Gf.Matrix4d | None = None) -> list[dict]:
        """One glTF primitive per material on the mesh: its own, and one for each face subset."""
        mesh = UsdGeom.Mesh(prim)
        tc = Usd.TimeCode(time)
        counts = attr_value(mesh.GetFaceVertexCountsAttr(), tc)
        indices = attr_value(mesh.GetFaceVertexIndicesAttr(), tc)
        points = attr_value(mesh.GetPointsAttr(), tc)
        if not counts or not indices or not points:
            return []
        reverse = attr_value(mesh.GetOrientationAttr(), tc) == UsdGeom.Tokens.leftHanded
        double_sided = bool(attr_value(mesh.GetDoubleSidedAttr(), tc))
        local = [Gf.Vec3d(p[0], p[1], p[2]) for p in points]
        normal_xform = None
        if point_xform is not None:
            local = [point_xform.Transform(p) for p in local]
            normal_xform = point_xform.GetInverse().GetTranspose()
            if point_xform.GetDeterminant3() < 0.0:  # a mirror baked into the points turns faces inside out
                reverse = not reverse
        tick(0)
        whole = triangulate_corners(counts, indices, reverse=reverse, points=local)
        depth = functools.cache(lambda: mean_depth(local, whole[0]))  # of the whole shape, whichever faces are glass
        primitives = []
        for binder, bound, faces in material_parts(prim):
            tick(0)
            tri_points, tri_corners, tri_faces = select_faces(*whole, faces)
            if not tri_points:
                continue
            look = read_look(bound, tc)
            if bound is None:
                look.base = display_color(prim)[0] or look.base
            self.ledger.material(bound, losses(look, FORMAT))
            uv_name = next((ref.uv for ref in gltf_maps(look)[0].values() if ref.uv), None)
            normals = _read_normals(mesh, local, tri_points, tri_corners, tri_faces, time,
                                    normal_xform=normal_xform)
            if _inside_out(local, normals, tri_points):
                for i in range(1, len(tri_points), 3):
                    for corners in (tri_points, tri_corners, normals):
                        corners[i], corners[i + 1] = corners[i + 1], corners[i]
            tick(0)
            uv = _uvs(prim, tri_points, tri_corners, tri_faces, len(points), time, uv_name=uv_name)
            positions, expanded_normals, expanded_uv, indices_out = expand_vertices(local, normals, uv, tri_points)
            attributes = {"POSITION": glb.accessor(positions, "float", "VEC3", minmax=True),
                          "NORMAL": glb.accessor(expanded_normals, "float", "VEC3")}
            if expanded_uv:
                attributes["TEXCOORD_0"] = glb.accessor(expanded_uv, "float", "VEC2")
            primitive: dict = {
                "attributes": attributes,
                "indices": glb.accessor(indices_out, "uint", "SCALAR", target=34963),
                "mode": 4,
                "material": glb.material(bound, prim.GetName(), look, double_sided=double_sided,
                                         thickness=depth() if look.transmission else 0.0),
            }
            mappings = _variant_mappings(glb, binder, self.inv, self.ledger, double_sided=double_sided,
                                          depth=depth)
            if mappings:
                primitive["extensions"] = {"KHR_materials_variants": {"mappings": mappings}}
            primitives.append(primitive)
        return primitives

    def _share_key(self, prim) -> tuple | None:
        """What makes two instances of one USD mesh the same glTF mesh. None when it cannot be shared."""
        if not prim.IsInstanceProxy() or _material_sets_above(prim, self.inv):
            return None
        looks = tuple(str(m.GetPath()) if m else str(display_color(prim)[0]) for _, m, _f in material_parts(prim))
        return (str(prim.GetPrimInPrototype().GetPath()), looks)

    def _mesh(self, glb: _Glb, prim) -> None:
        t = stage_time(prim)
        if not is_visible(prim, Usd.TimeCode(t)):
            return
        world = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode(t))
        trs = _trs(prim, t)
        bake = None
        if not _holds(trs, world):  # a node has no shear: put it in the points, unless the prim moves
            if _animated(prim, self.inv.time_range):
                self.ledger.sheared.append(str(prim.GetPath()))
            else:
                bake, trs = world, {"translation": [0.0] * 3, "rotation": [0.0, 0.0, 0.0, 1.0], "scale": [1.0] * 3}
        key = self._share_key(prim) if bake is None else None
        index = self._shared.get(key) if key else None
        if index is None:
            primitives = self._build_primitives(glb, prim, t, point_xform=bake)
            if not primitives:
                return
            glb.doc["meshes"].append({"name": prim.GetName(), "primitives": primitives})
            index = len(glb.doc["meshes"]) - 1
            if key:
                self._shared[key] = index
        self.ledger.written.add(str(prim.GetPath()))
        node = glb.node(name=str(prim.GetPath()), mesh=index, **_node_fields(trs), **self._unlit(prim.GetPath()))
        self._animate(glb, prim, node)

    def _unlit(self, path) -> dict:
        """The numbers of the linked lights that skip an object, as node extras. Another viewer ignores them."""
        skips = [n for n, query in self.links.values() if not query.IsPathIncluded(path)]
        return {"extras": {"web": {"unlit": skips}}} if skips else {}

    def _linked(self, prim, light: dict) -> dict:
        """A light's extras, with its number when it is linked."""
        if str(prim.GetPath()) in self.links:
            light = {**light, "link": self.links[str(prim.GetPath())][0]}
        return {"extras": {"web": {"light": light}}} if light else {}

    def _instancer(self, glb: _Glb, prim) -> None:
        t = stage_time(prim)
        tc = Usd.TimeCode(t)
        if not is_visible(prim, tc):
            return
        instancer = UsdGeom.PointInstancer(prim)
        positions = attr_value(instancer.GetPositionsAttr(), tc)
        prototypes = instancer.GetPrototypesRel().GetTargets()
        if not positions or not prototypes:
            return
        orientations = attr_value(instancer.GetOrientationsAttr(), tc)
        scales = attr_value(instancer.GetScalesAttr(), tc)
        groups = instance_groups(instancer, tc)
        if not groups:
            return

        stage = prim.GetStage()
        base_trs = _trs(prim, t)
        for p_idx, inst_list in sorted(groups.items()):
            proto = stage.GetPrimAtPath(prototypes[p_idx])
            if not proto or not proto.IsValid():
                continue
            parts: dict[str, tuple[dict, list]] = {}  # which lights skip it -> (extras, primitives)
            for p_mesh in prototype_prims(proto):
                tick(0)
                if not p_mesh.IsA(UsdGeom.Mesh):
                    continue  # reported by the profile
                built = self._build_primitives(glb, p_mesh, t, point_xform=prototype_xform(p_mesh, proto, tc))
                if built:
                    # A prototype kept elsewhere is lit as the instancer is.
                    own = p_mesh.GetPath() if p_mesh.GetPath().HasPrefix(prim.GetPath()) else prim.GetPath()
                    extras = self._unlit(own)
                    parts.setdefault(str(extras), (extras, []))[1].extend(built)
                    self.ledger.written.add(str(p_mesh.GetPath()))
            if not parts:
                continue

            trans_vals = [[float(positions[i][0]), float(positions[i][1]), float(positions[i][2])]
                          for i in inst_list]
            inst_attrs: dict = {
                "TRANSLATION": glb.accessor(trans_vals, "float", "VEC3", target=None),
            }
            if orientations is not None and len(orientations) > 0:
                rot_vals = []
                for i in inst_list:
                    if i < len(orientations):
                        q = orientations[i]
                        im = q.GetImaginary()
                        qx, qy, qz, qw = float(im[0]), float(im[1]), float(im[2]), float(q.GetReal())
                        length = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
                        if length > 1e-12:
                            rot_vals.append([qx / length, qy / length, qz / length, qw / length])
                        else:
                            rot_vals.append([0.0, 0.0, 0.0, 1.0])
                    else:
                        rot_vals.append([0.0, 0.0, 0.0, 1.0])
                inst_attrs["ROTATION"] = glb.accessor(rot_vals, "float", "VEC4", target=None)
            if scales is not None and len(scales) > 0:
                scale_vals = []
                for i in inst_list:
                    if i < len(scales):
                        s = scales[i]
                        scale_vals.append([float(s[0]), float(s[1]), float(s[2])])
                    else:
                        scale_vals.append([1.0, 1.0, 1.0])
                inst_attrs["SCALE"] = glb.accessor(scale_vals, "float", "VEC3", target=None)

            glb.extension("EXT_mesh_gpu_instancing")
            node_name = str(prim.GetPath()) if len(groups) == 1 else f"{prim.GetPath()}[{p_idx}]"
            for n, (extras, primitives) in enumerate(parts.values()):
                glb.doc["meshes"].append({"name": proto.GetName(), "primitives": primitives})
                node = glb.node(name=f"{node_name}#{n}" if n else node_name, mesh=len(glb.doc["meshes"]) - 1,
                                **_node_fields(base_trs), **extras,
                                extensions={"EXT_mesh_gpu_instancing": {"attributes": inst_attrs}})
                self._animate(glb, prim, node)

    def _animate(self, glb: _Glb, prim, node: int) -> None:
        """Bake a moving node's local-to-world as glTF animation channels."""
        if not _animated(prim, self.inv.time_range):
            return
        stage = prim.GetStage()
        start, end = (int(t) for t in self.inv.time_range)
        fps = stage.GetTimeCodesPerSecond() or stage.GetFramesPerSecond() or 24.0
        step = max(1, round((end - start + 1) / 600))  # keep a long shot's file bounded
        frames = list(range(start, end + 1, step))
        if frames[-1] != end:
            frames.append(end)
        tick(0)
        samples = [_trs(prim, frame) for frame in frames]
        times = [(frame - start) / float(fps) for frame in frames]

        input_accessor = None
        animation = glb.doc["animations"][0] if glb.doc["animations"] else None
        for path in ("translation", "rotation", "scale"):
            values = [list(sample[path]) for sample in samples]
            if path == "rotation":
                # Keep quaternion sign continuous so LINEAR interpolation takes the shortest arc.
                for i in range(1, len(values)):
                    prev, curr = values[i - 1], values[i]
                    if sum(a * b for a, b in zip(prev, curr)) < 0.0:
                        values[i] = [-c for c in curr]
            if all(_same({path: values[0]}, {path: v}) for v in values[1:]):
                continue  # this channel never moves
            if animation is None:
                glb.doc["animations"].append({"name": "take", "channels": [], "samplers": []})
                animation = glb.doc["animations"][0]
            if input_accessor is None:
                input_accessor = glb.accessor(times, "float", "SCALAR", minmax=True, target=None)
            output = glb.accessor(values, "float", "VEC4" if path == "rotation" else "VEC3", target=None)
            animation["samplers"].append({"input": input_accessor, "output": output,
                                          "interpolation": "LINEAR"})
            animation["channels"].append({"sampler": len(animation["samplers"]) - 1,
                                          "target": {"node": node, "path": path}})

    def _camera(self, glb: _Glb, prim) -> None:
        t = stage_time(prim)
        tc = Usd.TimeCode(t)
        camera = UsdGeom.Camera(prim)
        focal = float(attr_value(camera.GetFocalLengthAttr(), tc) or 35.0)
        v_aperture = float(attr_value(camera.GetVerticalApertureAttr(), tc) or 20.25)
        h_aperture = float(attr_value(camera.GetHorizontalApertureAttr(), tc) or 0.0)
        clip = attr_value(camera.GetClippingRangeAttr(), tc)
        # USD measures the range in the camera's own units; glTF in metres, with the node's scale ignored.
        world = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(tc)
        metres = world.TransformDir(Gf.Vec3d(0, 0, -1)).GetLength() * stage_metres(prim.GetStage())
        znear = max(1e-4, float(clip[0]) * metres) if clip else 0.05
        zfar = float(clip[1]) * metres if clip else 1000.0
        if zfar <= znear:
            zfar = znear + 1.0
        persp: dict = {
            "yfov": 2.0 * math.atan(v_aperture / (2.0 * max(1e-4, focal))),
            "znear": znear,
            "zfar": zfar,
        }
        if h_aperture > 0.0 and v_aperture > 0.0:
            persp["aspectRatio"] = h_aperture / v_aperture
        glb.doc["cameras"].append({"type": "perspective", "perspective": persp})
        node = glb.node(name=str(prim.GetPath()), camera=len(glb.doc["cameras"]) - 1,
                        **_node_fields(_trs(prim, t)))
        self._animate(glb, prim, node)

    def _light(self, glb: _Glb, prim, entry_file: Path) -> None:
        kind = prim.GetTypeName()
        t = stage_time(prim)
        tc = Usd.TimeCode(t)
        if not is_visible(prim, tc):
            return
        light = read_light(prim, tc)
        name = str(prim.GetPath())
        if kind in AREA:
            node = glb.node(name=name, **_node_fields(_trs(prim, t)),
                            **self._linked(prim, area_light(prim, light, tc)))
            self._animate(glb, prim, node)
            return
        if kind in DOMES:
            image, problem = sky_image(prim, tc)
            if problem or self._has_dome:
                return  # reported by the profile
            self._has_dome = True
            sky = {"type": "dome", "color": list(light.color), "radiance": light.strength}
            if image:
                self._sky = entry_file.with_name(f"{entry_file.stem}_sky{image.suffix.lower()}")
                shutil.copyfile(image, self._sky)
                sky["uri"] = quote(self._sky.name)
            turn = {"rotation": _trs_of(sky_rotation(prim, tc))["rotation"], "translation": [0.0] * 3,
                    "scale": [1.0] * 3}
            glb.node(name=name, **_node_fields(turn), **self._linked(prim, sky))
            return
        if kind not in PUNCTUAL:
            return
        entry: dict = {"type": "directional" if kind == "DistantLight" else "point",
                       "color": list(light.color), "intensity": punctual_intensity(prim, light, tc)}
        if light.cone and kind != "DistantLight":
            entry["type"] = "spot"
            entry["spot"] = {"innerConeAngle": light.cone[0], "outerConeAngle": light.cone[1]}
        lights = glb.doc.setdefault("extensions", {}).setdefault("KHR_lights_punctual", {"lights": []})["lights"]
        lights.append(entry)
        glb.extension("KHR_lights_punctual")
        extras = self._linked(prim, {} if casts_shadow(prim, tc) else {"shadow": False})
        node = glb.node(name=name, **_node_fields(_trs(prim, t)), **extras,
                        extensions={"KHR_lights_punctual": {"light": len(lights) - 1}})
        self._animate(glb, prim, node)


def _settings_extras(settings) -> dict:
    """The seven /WebSettings values, as data for the player; glTF has nowhere else to put them."""
    if settings is None:
        return {}
    return {"web": {"title": settings.title, "camera": settings.camera,
                    "hudVariantSets": settings.hudVariantSets, "showProxy": settings.showProxy,
                    "backgroundBlur": settings.backgroundBlur,
                    "exposureOffset": settings.exposureOffset, "showHud": settings.showHud}}
