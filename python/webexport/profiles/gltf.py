"""glTF profile: what a stage loses on its way into a .glb.

Blueprint 4.2 and 4.6, mission M7. The answer is fixed by docs/decisions/0001-gltf-writer.md:
the writer is pure Python, so this profile must report exactly the places where pure Python
cannot reproduce the stage.

    blocks    a texture glTF can never carry (.rat, .tx, UDIM, .exr, .hdr, .tga), a missing image,
              a composition error
    changes   subdivision shipped as its cage, geometry variants reduced to the selected option,
              rect and disk lights shown by the exported page only,
              volumes dropped, MaterialX falling back to UsdPreviewSurface values, an animated
              attribute the writers do not bake
    note      what survives in another form: instancing, flattened references and payloads,
              PNG/JPEG images embedded in the file, xform animation baked, the current time
              sample of everything else

The profile never judges what the writer then does with textures or lights; it reports the
translation, and the writer's structural validation catches its own mistakes.
"""
from __future__ import annotations

from ..inventory import Inventory, animated_attributes, xform_animated
from ..lights import AREA, DOMES, PUNCTUAL, read_light, sky_image
from ..meshes import stage_time_code
from ..report import LossItem
from ..surfaces import gltf_maps
from .shared import left_behind_items, one_frame_items, stage_items, translated_items, translations

EMBEDDABLE = {".png", ".jpg", ".jpeg"}


def _item(severity, feature, paths, becomes, fix=None, of=None) -> LossItem:
    paths = [p for p in paths if p]
    return LossItem(severity, feature, len(paths), paths[:3], becomes, fix, of)


class GltfProfile:
    name = "gltf"
    extensions = (".glb",)

    def __init__(self, inv: Inventory, stage=None):
        self.inv = inv
        self.stage = stage  # the live stage, for the animated-attribute check; None skips it

    # -- the pieces ------------------------------------------------------------------
    def _images(self) -> list[LossItem]:
        material_images = {t for m in self.inv.materials if m.path not in self.looks for t in m.textures}
        items = []
        bad = [t.path for t in self.inv.textures
               if t.path in material_images and not t.is_udim and t.ext not in EMBEDDABLE]
        if bad:
            items.append(_item("blocks", "image_format", bad, "not embeddable in a .glb",
                               "convert the image to PNG or JPEG"))
        missing = [t.path for t in self.inv.textures
                   if t.path in material_images and not t.is_udim and t.ext in EMBEDDABLE and not t.exists]
        if missing:
            items.append(_item("blocks", "missing_image", missing, "missing, so the file would not load",
                               "fix the path, or put the file there"))
        udim = [t.path for t in self.inv.textures if t.path in material_images and t.is_udim]
        if udim:
            items.append(_item("blocks", "udim_texture", udim, "not loaded: glTF has no UDIM",
                               "bake the tiles to one map"))
        if self.inv.composition.errors:
            items.append(_item("blocks", "composition_error", self.inv.composition.errors,
                               "part of the stage does not load", "fix or remove the broken reference, payload or sublayer"))
        good = [t.path for t in self.inv.textures
                if t.path in material_images and not t.is_udim and t.exists and t.ext in EMBEDDABLE]
        good += sorted({ref.path.as_posix() for look in self.looks.values() for ref in gltf_maps(look)[0].values()} - set(good))
        if good:
            items.append(_item("note", "embedded_image", good, "embedded in the .glb, PNG or JPEG unchanged"))
        return items

    def _geometry(self) -> list[LossItem]:
        items = []
        subd = [m.path for m in self.inv.meshes if m.subdiv_scheme not in ("none", "")]
        if subd:
            items.append(_item("changes", "subdivision", subd, "the cage, not the limit surface",
                               "tessellate in Houdini before export if the smooth shape matters"))
        geo_variants = [f"{v.prim_path}:{v.set_name}" for v in self.inv.variant_sets
                        if v.kind in ("geometry", "mixed")]
        if geo_variants:
            items.append(_item("changes", "geometry_variant", geo_variants,
                               "the selected option only; the others are not in the file",
                               "export one file per look if the viewer must switch"))
        mat_variants = [f"{v.prim_path}:{v.set_name}" for v in self.inv.variant_sets if v.kind == "material"]
        if mat_variants:
            items.append(_item("note", "material_variant", mat_variants,
                               "KHR_materials_variants: every look is in the file and the player picks one"))
        if self.inv.volumes:
            items.append(_item("changes", "volume", self.inv.volumes, "dropped; glTF has no volume prim"))
        moved = xform_animated(self.stage) if self.stage is not None else []
        if moved:
            n = len(moved)
            items.append(_item("note", "animation", moved,
                               f"xform animation on {n} prim{'s' if n != 1 else ''} baked as glTF "
                               "animations; other animated attributes are not"))
            if self.inv.time_range and (self.inv.time_range[1] - self.inv.time_range[0] + 1) > 600:
                span = int(self.inv.time_range[1] - self.inv.time_range[0] + 1)
                items.append(_item("note", "animation_decimated", moved,
                                   f"range of {span} frames decimated to at most 600 samples"))
        moving = animated_attributes(self.stage) if self.stage is not None else []
        if moving:
            items.append(_item("changes", "animated_attribute", moving,
                               "the current time sample only; only transforms are baked"))
        items += translated_items(self.looks, self.inv) + left_behind_items(self.inv, self.stage, self.name, self.looks)
        return items + (one_frame_items(self.stage) if self.stage is not None else [])

    def _lights(self) -> list[LossItem]:
        """Punctual lights are glTF's own. Area lights and the dome travel as extras, and only the
        page written beside the .glb (viewer/page) reads those."""
        items = []
        by_type = {}
        for light in self.inv.lights:
            by_type.setdefault(light.type, []).append(light.path)
        kept = [p for t in PUNCTUAL for p in by_type.pop(t, ())]
        if kept:
            items.append(_item("note", "punctual_light", kept,
                               "a KHR_lights_punctual light, same brightness, no size"))
        area = [f"{t} {p}" for t in AREA for p in by_type.pop(t, ())]
        if area:
            items.append(_item("changes", "area_light", area,
                               "in the exported page only, and it casts no shadow"))
        domes = [p for t in DOMES for p in by_type.pop(t, ())]
        items += self._domes(domes)
        dropped = [f"{t} {p}" for t, paths in by_type.items() for p in paths]
        if dropped:
            items.append(_item("changes", "light_dropped", dropped, "dropped; glTF and three.js have no such light",
                               "bake its effect into the stage, or accept an unlit export"))
        return items

    def _domes(self, domes: list[str]) -> list[LossItem]:
        items, unusable, tinted = [], {}, []
        for path in domes if self.stage is not None else ():
            prim = self.stage.GetPrimAtPath(path)
            image, fix = sky_image(prim)
            if fix:
                unusable[path] = fix
            elif image and image.suffix.lower() not in (".hdr", ".exr") and set(read_light(prim).color) != {1.0}:
                tinted.append(path)
        good = [p for p in domes if p not in unusable]
        if good:
            items.append(_item("note", "dome_light", good[:1],
                               "the sky, in the exported page only"))
        if good[1:]:
            items.append(_item("changes", "second_dome", good[1:], "dropped; a three.js scene has one sky",
                               "combine the domes into one image"))
        if unusable:
            items.append(_item("changes", "sky_image", list(unusable), "dropped; a browser cannot read its image",
                               next(iter(unusable.values()))))
        if tinted:
            items.append(_item("changes", "sky_tint", tinted, "the image without the light's colour",
                               "use a .hdr or .exr, or bake the colour in"))
        moving = [p for p in xform_animated(self.stage) if p in good[:1]] if self.stage is not None else []
        if moving:
            items.append(_item("changes", "moving_dome", moving, "held at its first frame"))
        return items

    def _composition(self) -> list[LossItem]:
        items = []
        arcs = [p for p, _ in self.inv.composition.references] + \
               [p for p, _ in self.inv.composition.payloads]
        if arcs:
            items.append(_item("note", "composition_flattened", arcs,
                               "flattened into the file; the arcs do not survive"))
        if self.inv.instancers:
            items.append(_item("note", "instancing", [i.path for i in self.inv.instancers],
                               "EXT_mesh_gpu_instancing: one mesh, many transforms"))
        cameras = [c.path for c in self.inv.cameras if c.projection != "perspective"]
        if cameras:
            items.append(_item("changes", "orthographic_camera", cameras, "written as perspective"))
        materialx = [m.path for m in self.inv.materials if m.kind == "materialx" and m.path not in self.looks]
        if materialx:
            items.append(_item("changes", "materialx", materialx,
                               "its UsdPreviewSurface, else plain values and images",
                               "bind a UsdPreviewSurface, or accept the approximation"))
        other = [m.path for m in self.inv.materials if m.kind == "other" and m.path not in self.looks]
        if other:
            items.append(_item("changes", "shader_not_read", other,
                               "renderer-specific or unbound shader falls back to default colour",
                               "add a UsdPreviewSurface to the material", len(self.inv.materials)))
        parts = []
        if self.inv.up_axis and self.inv.up_axis.upper() != "Y":
            parts.append(f"{self.inv.up_axis}-up rotated to Y-up")
        if self.inv.meters_per_unit and abs(self.inv.meters_per_unit - 1.0) > 1e-6:
            parts.append(f"{self.inv.meters_per_unit:g} m/unit scaled to metres")
        if parts:
            items.append(LossItem("note", "stage_units", 1, [self.inv.root_layer], "; ".join(parts)))
        return items

    # -- the contract ----------------------------------------------------------------
    def assess(self, inv: Inventory) -> list[LossItem]:
        self.inv = inv
        self.looks = translations(self.stage, inv, stage_time_code(self.stage)) if self.stage is not None else {}
        items = self._images() + self._geometry() + self._lights() + self._composition()
        if self.stage is not None:
            items += stage_items(self.stage, inv, self.name, stage_time_code(self.stage))
        return [i for i in items if i.count]
