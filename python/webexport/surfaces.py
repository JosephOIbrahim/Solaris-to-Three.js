"""One reading of a material, shared by the writers and the loss reports.

read_surface() returns the values and image maps a flat format can use, and names every authored
input it could not use. gltf_maps() and x3d_maps() say which maps each format takes and which it
drops. The profile reports from the same functions the writer draws from, so a map cannot be
dropped in one place and forgotten in the other.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path

from pxr import Usd, UsdShade

from . import images

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


@dataclass(frozen=True)
class MapRef:
    path: Path
    channel: str = "rgb"      # the output it is read from: rgb, r, g, b or a
    uv: str | None = None     # the primvar its reader names
    wrap: tuple[str, str] = ("repeat", "repeat")


@dataclass
class Surface:
    base: tuple = (0.8, 0.8, 0.8)
    metal: float = 0.0
    rough: float = 0.5
    opacity: float = 1.0
    threshold: float = 0.0
    emissive: tuple = (0.0, 0.0, 0.0)
    maps: dict[str, MapRef] = field(default_factory=dict)  # color, metal, rough, opacity, emissive, normal, occlusion
    lost: list[str] = field(default_factory=list)          # inputs no flat format gets
    # Only glTF holds the rest, and only renderman.py fills it in.
    tint: tuple = (1.0, 1.0, 1.0)      # what the colour map is multiplied by
    transmission: float = 0.0
    thin: bool = False                 # a sheet: light passes without bending
    fade_color: tuple = (1.0, 1.0, 1.0)
    fade_distance: float = 0.0         # in stage units; 0 is clear all the way through
    ior: float = 1.5
    specular: float = 1.0
    specular_color: tuple = (1.0, 1.0, 1.0)
    coat: float = 0.0
    coat_rough: float = 0.0
    sheen_color: tuple = (0.0, 0.0, 0.0)
    sheen_rough: float = 0.0
    film: float = 0.0
    film_ior: float = 1.3
    film_thickness: float = 0.0        # nanometres
    diffuse_rough: float = 0.0
    source: str = ""                   # the renderer's surface this was translated from
    approx: list[str] = field(default_factory=list)   # in the file, but it will not look the same
    blocked: list[str] = field(default_factory=list)  # why a stand-in is better than this translation

    def look(self) -> str:
        """Everything that is drawn, for telling two variant looks apart."""
        said = ("lost", "approx", "blocked", "source")
        return repr([(f.name, sorted(self.maps.items()) if f.name == "maps" else getattr(self, f.name))
                     for f in fields(self) if f.name not in said])


# input name -> the slot it fills, per shader family
_PREVIEW = {"diffuseColor": "color", "metallic": "metal", "roughness": "rough", "opacity": "opacity",
            "opacityThreshold": "threshold", "emissiveColor": "emissive", "normal": "normal",
            "occlusion": "occlusion"}
_STANDARD = {"base_color": "color", "metalness": "metal", "specular_roughness": "rough", "opacity": "opacity",
             "emission_color": "emissive", "normal": "normal"}
_OPENPBR = {"base_color": "color", "base_metalness": "metal", "specular_roughness": "rough",
            "geometry_opacity": "opacity", "emission_color": "emissive", "geometry_normal": "normal"}
# inputs a flat format has no slot for, with the value that means "off"
_PREVIEW_OFF = {"clearcoat": 0.0, "ior": 1.5, "useSpecularWorkflow": 0, "displacement": 0.0}
_STANDARD_OFF = {"transmission": 0.0, "subsurface": 0.0, "sheen": 0.0, "coat": 0.0, "thin_film_thickness": 0.0,
                 "specular_anisotropy": 0.0, "diffuse_roughness": 0.0}
_OPENPBR_OFF = {"transmission_weight": 0.0, "subsurface_weight": 0.0, "coat_weight": 0.0, "fuzz_weight": 0.0,
                "thin_film_weight": 0.0, "emission_luminance": 0.0, "specular_roughness_anisotropy": 0.0,
                "base_diffuse_roughness": 0.0}
_COLOUR_SLOTS = ("color", "emissive", "normal")
# nodes that only fetch or route a value; anything else between an image and the surface is maths
_ROUTING = ("UsdUVTexture", "UsdPrimvarReader", "UsdTransform2d", "ND_UsdUVTexture", "ND_UsdPrimvarReader",
            "ND_image", "ND_tiledimage", "ND_texcoord", "ND_geompropvalue", "ND_normalmap", "ND_separate",
            "ND_extract", "ND_convert", "ND_swizzle")
_WRAP = {"clamp": "clamp", "black": "clamp", "constant": "clamp", "mirror": "mirror"}


def clamp01(value: float) -> float:
    return 0.0 if value < 0.0 else (1.0 if value > 1.0 else value)


def attr_value(attr, tc: Usd.TimeCode):
    """Read an attribute at tc, falling back to Default() then EarliestTime()."""
    if not attr or not attr.IsValid():
        return None
    val = attr.Get(tc)
    if val is None and tc != Usd.TimeCode.Default():
        val = attr.Get(Usd.TimeCode.Default())
    if val is None and attr.GetNumTimeSamples() > 0:
        val = attr.Get(Usd.TimeCode.EarliestTime())
    return val


def input_value(inp, tc: Usd.TimeCode, _visited: set[str] | None = None):
    """Read a UsdShade.Input value, following interface connections on Material/NodeGraph."""
    if not inp:
        return None
    _visited = set() if _visited is None else _visited
    if inp.HasConnectedSource():
        for src in UsdShade.ConnectableAPI.GetConnectedSources(inp)[0]:
            key = f"{src.source.GetPrim().GetPath()}:{src.sourceName}"
            if key in _visited:
                continue
            _visited.add(key)
            upstream = src.source.GetInput(src.sourceName)
            if upstream:
                val = input_value(upstream, tc, _visited)
                if val is not None:
                    return val
    return attr_value(inp.GetAttr(), tc)


def resolve_asset(attr, asset, tc: Usd.TimeCode) -> Path | None:
    """Resolve an Sdf.AssetPath using resolvedPath or layer-anchored relative resolution."""
    if not asset or not asset.path:
        return None
    if asset.resolvedPath and Path(asset.resolvedPath).exists():
        return Path(asset.resolvedPath)
    raw = Path(asset.path)
    if raw.is_absolute():
        return raw
    layers = []
    for time_code in (tc, Usd.TimeCode.Default()):
        layers += [spec.layer.realPath for spec in attr.GetPropertyStack(time_code)]
    layers.append(attr.GetPrim().GetStage().GetRootLayer().realPath)
    for real in layers:
        if real:
            candidate = (Path(real).parent / asset.path).resolve()
            if candidate.exists():
                return candidate
    return raw


def upstream(start) -> list[UsdShade.Shader]:
    """Every shader feeding an input, nearest first. Cycle-safe."""
    visited: set[str] = set()
    queue, shaders = [start], []
    while queue:
        for src in UsdShade.ConnectableAPI.GetConnectedSources(queue.pop(0))[0]:
            prim = src.source.GetPrim()
            key = f"{prim.GetPath()}:{src.sourceName if prim.IsA(UsdShade.NodeGraph) else ''}"
            if key in visited:
                continue
            visited.add(key)
            if prim.IsA(UsdShade.Shader):
                shader = UsdShade.Shader(prim)
                shaders.append(shader)
                queue += [i for i in shader.GetInputs() if i.HasConnectedSource()]
            elif prim.IsA(UsdShade.NodeGraph):
                graph = UsdShade.NodeGraph(prim)
                port = graph.GetOutput(src.sourceName) or graph.GetInput(src.sourceName)
                if port and port.HasConnectedSource():
                    queue.append(port)
    return shaders


def _is(value, expected) -> bool:
    try:
        return all(abs(float(a) - b) < 1e-6 for a, b in zip(value, expected))
    except TypeError:
        return False


def _channel(inp, slot: str, tc) -> str:
    """Which channel of the image reaches the input, from the output it is wired to."""
    producers = [a for a in inp.GetValueProducingAttributes() if a.GetName().startswith("outputs:")]
    name = producers[0].GetName().split(":")[-1] if producers else ""
    if name in ("r", "g", "b", "a", "rgb"):
        return name
    if name in ("outr", "outg", "outb", "outa", "outx", "outy", "outz"):
        return {"x": "r", "y": "g", "z": "b"}.get(name[-1], name[-1])
    if producers:
        node = UsdShade.Shader(producers[0].GetPrim())
        if str(node.GetShaderId() or "").startswith("ND_extract"):
            return "rgba"[min(3, int(input_value(node.GetInput("index"), tc) or 0))]
    return "rgb" if slot in _COLOUR_SLOTS else "r"


def _map(inp, slot: str, tc) -> tuple[MapRef | None, list[str]]:
    """(the image behind a connected input, what about it is lost)."""
    path, uv, lost, wrap = None, None, [], ("repeat", "repeat")

    def moved(shader, name, rest) -> bool:
        value = input_value(shader.GetInput(name), tc)
        return value is not None and not _is(value, rest)

    for shader in upstream(inp):
        shader_id = str(shader.GetShaderId() or "")
        if not shader_id.startswith(_ROUTING):
            lost.append(f"through {shader_id or shader.GetPrim().GetName()}")
        file_input = shader.GetInput("file")
        if file_input and path is None:
            asset = input_value(file_input, tc)
            found = resolve_asset(file_input.GetAttr(), asset, tc) if getattr(asset, "path", None) else None
            if found is None or found.suffix.lower() not in IMAGE_TYPES:
                continue
            path = found
            names = ("wrapS", "wrapT") if "UsdUVTexture" in shader_id else ("uaddressmode", "vaddressmode")
            wrap = tuple(_WRAP.get(str(input_value(shader.GetInput(n), tc) or ""), "repeat") for n in names)
            if "UsdUVTexture" in shader_id:
                scale, bias = ((2,) * 3, (-1,) * 3) if slot == "normal" else ((1,) * 4, (0,) * 4)
                if moved(shader, "scale", scale) or moved(shader, "bias", bias):
                    lost.append("texture scale or bias")
                space = str(input_value(shader.GetInput("sourceColorSpace"), tc) or "auto")
                if space == ("raw" if slot in ("color", "emissive") else "sRGB"):
                    lost.append(f"colour space {space}")
            elif moved(shader, "uvtiling", (1, 1)) or moved(shader, "uvoffset", (0, 0)):
                lost.append("texture placement")
        elif shader_id.startswith("UsdTransform2d"):
            if (moved(shader, "scale", (1, 1)) or moved(shader, "translation", (0, 0))
                    or input_value(shader.GetInput("rotation"), tc)):
                lost.append("texture placement")
        elif shader_id.startswith("ND_normalmap"):
            if abs(float(input_value(shader.GetInput("scale"), tc) or 1.0) - 1.0) > 1e-6:
                lost.append("normal map strength")
        elif uv is None and ("PrimvarReader" in shader_id or shader_id.startswith("ND_geompropvalue")):
            name = input_value(shader.GetInput("varname") or shader.GetInput("geomprop"), tc)
            uv = str(name) if name else None
    return (MapRef(path, _channel(inp, slot, tc), uv, wrap) if path else None), (lost if path else [])


def surface_shader(material):
    """The shader output that shades this material, whichever render context carries it."""
    if not material:
        return None
    for context in (UsdShade.Tokens.universalRenderContext, "mtlx"):
        source = material.ComputeSurfaceSource(context)[0]
        if source and source.GetPrim().IsValid():
            return source
    return None


MATERIALS = "web:materials"  # on a Material, or on /WebSettings for the whole stage
STAND_IN = "standin"


def stand_in_wanted(material) -> bool:
    """True when the artist asked for the stand-in, on the material itself or for the whole stage."""
    prim = material.GetPrim()
    for owner in (prim, prim.GetStage().GetPrimAtPath("/WebSettings")):
        attr = owner.GetAttribute(MATERIALS) if owner else None
        value = attr.Get() if attr else None
        if value:
            return str(value) == STAND_IN
    return False


def read_look(material, tc: Usd.TimeCode = Usd.TimeCode.Default(), fmt: str = "gltf") -> Surface:
    """The surface a format draws. glTF has glass and coats, so it takes the renderer's own surface when
    that can be translated; every other format takes the stand-in beside it.

    A translation whose main colour or roughness cannot be read gives way to the stand-in, and the
    result's `blocked` says why. With no stand-in, or only the grey one Houdini adds by itself, a flat
    translation is still better.
    """
    from .renderman import translate
    look = translate(material, tc) if fmt == "gltf" and material else None
    if look is None:
        return read_surface(material, tc)
    if surface_shader(material) is None or not _web_reads(surface_shader(material)):
        return look
    if not look.blocked and not stand_in_wanted(material):
        return look
    stand_in = read_surface(material, tc)
    if not stand_in_wanted(material) and _automatic(material, stand_in):
        return look
    stand_in.blocked = look.blocked
    return stand_in


def _automatic(material, look: Surface) -> bool:
    """True for the UsdPreviewSurface Houdini puts on a RenderMan material by itself. It goes by the name
    Houdini gives it, the RenderMan node's own with "_preview" after it, and by there being no look in it:
    a colour or an image means someone worked on it."""
    from .renderman import renderman_shader
    theirs = renderman_shader(material)
    return (surface_shader(material).GetPrim().GetName() == f"{theirs.GetPrim().GetName()}_preview" and not look.maps
            and max(look.base) - min(look.base) < 1e-4 and not look.metal and not max(look.emissive))


def _web_reads(shader) -> bool:
    return str(shader.GetShaderId() or "").startswith(("UsdPreviewSurface", "ND_"))


def read_surface(material, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> Surface:
    """The surface the web's own shading models describe: UsdPreviewSurface, or MaterialX."""
    out = Surface()
    shader = surface_shader(material)
    if not shader:
        return out
    shader_id = str(shader.GetShaderId() or "")
    slots, off = _PREVIEW, _PREVIEW_OFF
    if "standard_surface" in shader_id:
        slots, off, out.rough = _STANDARD, _STANDARD_OFF, 0.2
    elif "open_pbr" in shader_id:
        slots, off, out.rough = _OPENPBR, _OPENPBR_OFF, 0.3

    values = {}
    for name, slot in slots.items():
        inp = shader.GetInput(name)
        if not inp:
            continue
        value = input_value(inp, tc)
        if value is not None:
            values[slot] = value
        if not inp.HasConnectedSource() or not upstream(inp):
            continue
        ref, lost = _map(inp, slot, tc)
        out.lost += [f"{name} {what}" for what in lost]
        if ref and slot != "threshold":
            out.maps[slot] = ref
        else:
            out.lost.append(name)

    def rgb(value):
        return tuple(max(0.0, float(c)) for c in value)

    if "color" in values:
        out.base = tuple(clamp01(c) for c in rgb(values["color"]))
    if "metal" in values:
        out.metal = clamp01(float(values["metal"]))
    if "rough" in values:
        out.rough = clamp01(float(values["rough"]))
    if "opacity" in values:
        v = values["opacity"]
        out.opacity = clamp01(float(v) if not hasattr(v, "__len__") else sum(map(float, v)) / len(v))
    if "threshold" in values:
        out.threshold = clamp01(float(values["threshold"]))
    if "emissive" in values:
        out.emissive = rgb(values["emissive"])
    if "normal" in values and "normal" not in out.maps and slots is _PREVIEW and not _is(values["normal"], (0, 0, 1)):
        out.lost.append("normal")

    if slots is not _PREVIEW:
        weight = input_value(shader.GetInput("base" if slots is _STANDARD else "base_weight"), tc)
        if weight is not None:
            out.base = tuple(clamp01(c * float(weight)) for c in out.base)
            if "color" in out.maps and abs(float(weight) - 1.0) > 1e-6:
                out.lost.append("base weight on a textured colour")
        # MaterialX glows only when its emission weight says so; the colour alone is white by default.
        glow = input_value(shader.GetInput("emission"), tc) if slots is _STANDARD else None
        glow = float(glow or 0.0)
        colour = out.emissive if "emissive" in values and "emissive" not in out.maps else (1.0, 1.0, 1.0)
        out.emissive = tuple(c * glow for c in colour)
        if not glow:
            out.maps.pop("emissive", None)
            out.lost = [name for name in out.lost if not name.startswith("emission_color")]
    elif "emissive" in out.maps:
        out.emissive = (1.0, 1.0, 1.0)

    for name, neutral in off.items():
        inp = shader.GetInput(name)
        if not inp:
            continue
        value = input_value(inp, tc)
        connected = inp.HasConnectedSource() and upstream(inp)
        if connected or (value is not None and abs(float(value) - neutral) > 1e-6):
            out.lost.append(name)
    return out


# ---- what each format takes ------------------------------------------------------------------

_LABEL = {"color": "colour map", "metal": "metallic map", "rough": "roughness map", "opacity": "opacity map",
          "emissive": "emissive map", "normal": "normal map", "occlusion": "occlusion map"}


def _one_uv(surface: Surface) -> tuple[dict[str, MapRef], list[str]]:
    """The maps that share the first map's UV set. The writers carry one set."""
    maps, lost, uv = {}, [], None
    for slot in ("color", "normal", "rough", "metal", "emissive", "occlusion", "opacity"):
        ref = surface.maps.get(slot)
        if ref is None:
            continue
        uv = uv or ref.uv or "st"
        if (ref.uv or "st") != uv:
            lost.append(_LABEL[slot] + " (second UV set)")
        else:
            maps[slot] = ref
    return maps, lost


def gltf_maps(surface: Surface) -> tuple[dict[str, MapRef], list[str]]:
    """(maps the .glb carries, names of the ones it cannot)."""
    maps, lost = _one_uv(surface)
    rough, metal = maps.get("rough"), maps.get("metal")
    if (rough or metal) and not usable_as_is(surface, rough, metal):
        clash = bool(rough and metal and rough.wrap != metal.wrap)
        for slot in ("rough", "metal"):
            if slot in maps and (clash or not images.can_decode(maps[slot].path)):
                lost.append(_LABEL[slot])
                del maps[slot]
    if "occlusion" in maps and maps["occlusion"].channel not in ("r", "rgb"):
        lost.append(_LABEL["occlusion"])
        del maps["occlusion"]
    if "opacity" in maps:  # glTF reads opacity from the colour image's alpha, nowhere else
        color = maps.get("color")
        if not (color and color.path == maps["opacity"].path and maps["opacity"].channel == "a"):
            lost.append(_LABEL["opacity"])
            del maps["opacity"]
    return maps, lost


def usable_as_is(surface: Surface, rough: MapRef | None, metal: MapRef | None) -> bool:
    """True when one existing image already has glTF's layout: roughness in green, metallic in blue."""
    if rough and metal:
        return (rough.path == metal.path and rough.wrap == metal.wrap
                and (rough.channel, metal.channel) == ("g", "b"))
    # With a constant metallic of 0 the blue channel is multiplied away, so any green will do.
    return bool(rough and surface.metal == 0.0 and (rough.channel == "g" or images.is_grey(rough.path)))


def x3d_maps(surface: Surface) -> tuple[dict[str, MapRef], list[str]]:
    """X3D v1 carries the colour map only; emission and opacity as constants."""
    maps = {"color": surface.maps["color"]} if "color" in surface.maps else {}
    lost = [_LABEL[slot] for slot in surface.maps if slot != "color"]
    if surface.threshold > 0.0:
        lost.append("opacity threshold")
    if max(surface.emissive) > 1.0 and "emissive" not in surface.maps:
        lost.append("emission above 1")
    return maps, lost


def losses(surface: Surface, fmt: str) -> list[str]:
    _, dropped = (gltf_maps if fmt == "gltf" else x3d_maps)(surface)
    return list(dict.fromkeys(surface.lost + dropped))
