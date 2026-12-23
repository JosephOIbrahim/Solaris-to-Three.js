"""The loss reports turned to face the scene: one Finding per problem, not one per format.

Each LossReport answers "what does this format lose?". An artist asks the other question: "what in my
scene needs work?". A texture that is missing is one job, even when four formats each report it.

    from webexport.findings import group
    for f in group(reports):
        print(f.severity, f.title, f.things, f.formats)

Two items are joined only when they are about the same topic, name the same things and have the same
count. ALIASES lists the feature keys that mean the same check in different profiles. Anything else
stays apart: two rows for one problem is untidy, one row for two problems is wrong.

A format with no item under a finding has not said "kept". It has said nothing, and cell() says so.

Pure Python: no pxr, no Houdini, no Qt.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
import re

from .report import SEVERITIES, LossItem, LossReport

NOT_REPORTED = "not reported"

# feature -> topic, for keys that name the same check in different profiles. Only for "blocks" and
# "changes": as a note, absolute_path and outside_file mean "copied in", which is not a missing file.
ALIASES = {
    "missing_file": "missing_file", "missing_image": "missing_file",
    "absolute_path": "missing_file", "outside_file": "missing_file",
    "texture_format": "image_format", "image_format": "image_format",
}

# topic -> what happened, in words an artist would use. A topic not listed falls back to its key.
TITLES = {
    "missing_file": "File not found",
    "image_format": "Image format a browser can't read",
    "composition_error": "Broken reference, payload or sublayer",
    "udim_texture": "UDIM texture",
    "materialx_no_uv": "Mesh has no UVs",
    "layer_format": "Layer format a browser can't read",
    "volume_file": "Volume file a browser can't draw",
    "unsaved_layer": "Layer not saved to disk",
    "var_path": "Path uses a $VAR",
    "dome_texture": "Dome texture is not .hdr",
    "sky_image": "Dome texture can't be read",
    "sky_tint": "Dome colour is left out",
    "second_dome": "More than one dome light",
    "moving_dome": "Dome light is animated",
    "approximated_light": "Light drawn as a point light",
    "area_light": "Area light",
    "light_dropped": "Light left out",
    "light_not_read": "Light not used by Quick Look",
    "light_shaping": "Light shaping left out",
    "light_linking": "Light linking left out",
    "light_links": "Light linking kept in the page",
    "shadow_linking": "Shadow linking left out",
    "light_link_part": "Light linked to part of a mesh",
    "ignored_light": "Light left out",
    "materialx": "MaterialX material simplified",
    "material_input": "Material input left out",
    "unrecognised_shader": "Shader node to check by eye",
    "renderer_only_shader": "Renderer-only shader",
    "renderer_surface": "Renderer material shown as its stand-in",
    "renderer_translated": "Renderer material translated",
    "shader_not_read": "Shader can't be read",
    "unbound_mesh": "Mesh has no material",
    "display_color": "Display colour flattened",
    "no_uv": "Mesh has no UVs",
    "uv_set": "UV set is missing",
    "subdivision": "Subdivision surface",
    "skinning": "Skinned mesh",
    "volume": "Volume",
    "not_a_mesh": "Not a polygon mesh",
    "nested_instancer": "Instancer inside an instancer",
    "instancer_looks": "Instances keep one look",
    "mesh_not_written": "Mesh missing from the file",
    "geometry_variant": "Variant changes geometry",
    "material_variant": "Look variants",
    "second_look_set": "Second set of looks",
    "one_frame": "Moves in Houdini, one frame here",
    "animated_attribute": "Animation other than transforms",
    "orthographic_camera": "Orthographic camera",
    "shear": "Sheared transform",
}

# topic -> what its things are, for a row about many of them. A file is always named.
NOUNS = {
    **dict.fromkeys(("renderer_surface", "renderer_translated", "shader_not_read", "materialx", "material_input"), "materials"),
    **dict.fromkeys(("area_light", "approximated_light", "ignored_light", "light_dropped", "light_not_read",
                     "light_shaping", "light_linking", "light_links", "shadow_linking", "rect_light", "disk_light", "punctual_light"), "lights"),
    **dict.fromkeys(("subdivision", "unbound_mesh", "no_uv", "uv_set", "materialx_no_uv", "skinning", "display_color"), "meshes"),
    **dict.fromkeys(("not_a_mesh", "untested_prim_type", "one_frame", "animated_attribute"), "objects"),
}
# topic -> what it does to the picture. Said in the headline once it holds for half of the scene's
# materials or lights: past that, a list of small differences would hide that the look is gone.
LOOK = {
    "shader_not_read": ("material can't be read", "materials can't be read"),
    "renderer_surface": ("material shows a stand-in", "materials show a stand-in"),
    "light_linking": ("light loses its linking", "lights lose their linking"),
}

_ERROR_ASSET = re.compile(r"@([^@]+)@")
_TYPED_PATH = re.compile(r"^[A-Za-z]\w* (/.*)$")  # "RectLight /lights/key"


@dataclass
class Finding:
    """One thing to fix or to know about, and what each format says of it."""

    topic: str
    severity: str  # the worst any format gives it
    count: int
    things: list[str] = field(default_factory=list)  # up to 3 files or prim paths
    formats: dict[str, LossItem] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return TITLES.get(self.topic) or self.topic.replace("_", " ").capitalize()

    @property
    def of(self) -> int | None:
        """How many things of this kind the scene has, when the formats say."""
        return max((i.of for i in self.formats.values() if i.of), default=None)

    @property
    def name(self) -> str:
        """What the row is about: the thing itself, or "76 of 82 materials" when a list would not help."""
        noun = NOUNS.get(self.topic)
        if noun and self.count > 3:
            return f"{self.count:,} of {self.of:,} {noun}" if self.of else f"{self.count:,} {noun}"
        return ""

    @property
    def fixes(self) -> dict[str, list[str]]:
        """fix -> the formats that ask for it, worst hit first. They can disagree: the USD folder takes
        an .exr that glTF does not, so one format's advice is never shown as if it held for all."""
        out: dict[str, list[str]] = {}
        for fmt, item in sorted(self.formats.items(), key=lambda kv: SEVERITIES.index(kv[1].severity)):
            if item.fix:
                out.setdefault(item.fix, []).append(fmt)
        return out

    def cell(self, fmt: str) -> tuple[str | None, str]:
        """(severity, what it becomes), or (None, "not reported") when this format has no such item."""
        item = self.formats.get(fmt)
        return (item.severity, item.becomes) if item else (None, NOT_REPORTED)


def thing(example: str) -> str:
    """The file or prim an example is about: a composition error names the file it could not open."""
    example = str(example)
    asset = _ERROR_ASSET.search(example)
    if asset:
        return asset[1]
    typed = _TYPED_PATH.match(example)
    return typed[1] if typed else example


def topic_of(item: LossItem) -> str:
    return item.feature if item.severity == "note" else ALIASES.get(item.feature, item.feature)


def group(reports: Iterable[LossReport]) -> list[Finding]:
    """One Finding per problem, worst first, then by how many formats it touches."""
    found: dict[tuple, Finding] = {}
    for report in reports:
        for item in report.items:
            topic, things = topic_of(item), [thing(e) for e in item.examples]
            key = (topic, item.count, tuple(things))
            if not things or report.format in getattr(found.get(key), "formats", {}):
                key += (report.format, item.feature)  # nothing to match on, or this format already has a line here
            f = found.setdefault(key, Finding(topic, item.severity, item.count, things))
            f.formats[report.format] = item
            if SEVERITIES.index(item.severity) < SEVERITIES.index(f.severity):
                f.severity = item.severity
    first = [topic for topic, _n, _of in changed_look(found.values())]  # what changes the picture most leads
    return sorted(found.values(), key=lambda f: (SEVERITIES.index(f.severity),
                                                 first.index(f.topic) if f.topic in first else len(first),
                                                 -len(f.formats)))


def changed_look(findings: Iterable[Finding]) -> list[tuple[str, int, int]]:
    """(topic, how many, of how many) for each LOOK topic that holds for at least half of the scene."""
    found = list(findings)
    out = []
    for topic in LOOK:
        mine = [f for f in found if f.topic == topic and f.of]
        count, of = sum(f.count for f in mine), max((f.of for f in mine), default=0)
        if of and count * 2 >= of:
            out.append((topic, min(count, of), of))
    return out
