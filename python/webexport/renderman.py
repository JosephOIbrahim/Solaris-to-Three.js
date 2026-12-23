"""RenderMan surfaces, translated to the values glTF's physical material can hold.

    look = translate(material, tc)      # a Surface, or None when RenderMan does not shade this material

PxrSurface adds separate lobes together; glTF has one layered material. So this reads what each lobe
puts on screen and solves for the glTF values that give the same amounts, instead of copying one
parameter to another. docs/renderman.md has the table, with what each parameter loses.

Every parameter falls back to RenderMan's own default, because Houdini leaves out any value that equals
it. Defaults and names: RenderMan 28's PxrSurface.args, PxrLayerSurface.args and PxrDisneyBsdf.args. The way back from a
colour and an index to PxrSurface: Pixar's UsdPreviewSurfaceParameters.osl and StandardSurfaceParameters.osl.

The result says what it could not do, in three lists the report reads:
    approx   in the file, but it will not look the same
    lost     not in the file
    blocked  the main colour or roughness comes from something no .glb can hold, so any stand-in is better
"""
from __future__ import annotations

import math
from pathlib import Path
import re

from pxr import Usd, UsdShade

from . import images
from .surfaces import (IMAGE_TYPES, MapRef, Surface, attr_value, clamp01, input_value, resolve_asset, upstream)

DIELECTRIC = 0.04  # what glass and plastic reflect facing the camera, and what glTF assumes: ior 1.5
OFF = 1e-4

_SPECULAR = {"FresnelMode": 0, "FaceColor": (0.0,) * 3, "EdgeColor": (0.0,) * 3, "FresnelShape": 5.0,
             "Ior": (1.5,) * 3, "ExtinctionCoeff": (0.0,) * 3, "ModelType": 0, "Anisotropy": 0.0}
_PXR = {
    "diffuseGain": 1.0, "diffuseColor": (0.18,) * 3, "diffuseRoughness": 0.0, "diffuseTransmitGain": 0.0,
    "diffuseDoubleSided": 0,
    **{f"specular{k}": v for k, v in _SPECULAR.items()}, "specularRoughness": 0.2,
    **{f"roughSpecular{k}": v for k, v in _SPECULAR.items()}, "roughSpecularRoughness": 0.6,
    **{f"clearcoat{k}": v for k, v in _SPECULAR.items()}, "clearcoatRoughness": 0.0, "clearcoatThickness": 0.0,
    "iridescenceFaceGain": 0.0, "iridescenceEdgeGain": 0.0, "iridescenceMode": 0, "iridescenceRoughness": 0.2,
    "iridescenceThickness": 800.0,
    "fuzzGain": 0.0, "fuzzColor": (1.0,) * 3, "fuzzConeAngle": 8.0,
    "subsurfaceType": 5, "subsurfaceGain": 0.0, "subsurfaceColor": (0.830, 0.791, 0.753),
    "shortSubsurfaceGain": 0.0, "shortSubsurfaceColor": (0.9,) * 3,
    "longSubsurfaceGain": 0.0, "longSubsurfaceColor": (0.8, 0.0, 0.0),
    "singlescatterGain": 0.0,
    "refractionGain": 0.0, "reflectionGain": 0.0, "refractionColor": (1.0,) * 3, "glassRoughness": 0.1,
    "glassRefractionRoughness": -1.0, "glassRefraction2Roughness": 0.0, "glassRefraction2Blend": 0.0,
    "glassAnisotropy": 0.0, "glassIor": 1.5, "thinGlass": 0, "ignoreFresnel": 0,
    "ssAlbedo": (0.0,) * 3, "extinction": (0.0,) * 3, "volumeGlow": (0.0,) * 3,
    "glowGain": 0.0, "glowColor": (1.0,) * 3, "presence": 1.0,
}
# PxrLayerSurface is PxrSurface with these differences.
_LAYER = {k: v for k, v in _PXR.items() if not k.startswith("glassRefraction2")} | {"glassRefractionRoughness": 0.1}

# The pattern nodes, input -> default, from RenderMan 28's compiled shaders. The first group makes the image
# unusable when it is changed. The second is a line in the report. The third only says how to filter or fetch.
_IMAGE_BREAKS = {
    "PxrTexture": {"firstChannel": (0, "from other channels of a texture"), "invertT": (1, "from a texture placed upside down"),
                   **{n: (rest, "from a texture that is graded in its node") for n, rest in (
                       ("colorScale", 1), ("colorOffset", 0), ("saturation", 1))}},
    "PxrNormalMap": {"firstChannel": (0, "from other channels of a texture"), "invertT": (1, "from a texture placed upside down"),
                     **{n: (0, f"from a normal map with {n} on") for n in ("flipX", "flipY", "invertBump", "reverse")}},
}
_IMAGE_LOSES = {
    "PxrTexture": {"blur": (0, "texture blur")},
    "PxrNormalMap": {"bumpScale": (1, "normal map strength"), "adjustAmount": (1, "normal map strength"),
                     "surfaceNormalMix": (0, "normal map strength"), "blur": (0, "texture blur")},
}
_IMAGE_READ = {"filename", "linearize", "swrap", "twrap", "alphaScale", "alphaOffset", "orientation", "disable", "manifold"}
_FETCH_ONLY = {"filter", "lerp", "missingColor", "missingAlpha", "mipBias", "maxResolution", "optimizeMemory", "verbosity"}
_PLACES = {"scaleS": 1, "scaleT": 1, "offsetS": 0, "offsetT": 0, "angle": 0}
_CHANNELS = {"resultRGB": "rgb", "resultR": "r", "resultG": "g", "resultB": "b", "resultA": "a", "resultN": "rgb",
             "rgb": "rgb", "r": "r", "g": "g", "b": "b", "a": "a"}
_DIRECTX = 1
_MOST_TILES = 10  # enough for an average
_TILES = re.compile(r"<(udim|u|v)>|_MAPID_", re.IGNORECASE)

_RANDOM = re.compile(r"r[A-Z]|.*[sS]eed|(source|varName|probability|scaleNormalizedPrimvar|enableRScaleT)$")
_NO_MOVE = {"calcRadius", "enableJacobianFilter", "jacobianRadiusMult", "__rfk_inDisplacement", "verbosity",
            "center"}  # filtering and logging; and a pivot, which does nothing until something turns or scales

_AMOUNTS = {  # lobe -> what turns it on
    "diffuse": ("diffuseGain",), "specular": ("specularFaceColor", "specularEdgeColor"),
    "roughSpecular": ("roughSpecularFaceColor", "roughSpecularEdgeColor"),
    "clearcoat": ("clearcoatFaceColor", "clearcoatEdgeColor"),
    "iridescence": ("iridescenceFaceGain", "iridescenceEdgeGain"), "fuzz": ("fuzzGain",),
    "subsurface": ("subsurfaceGain",), "shortSubsurface": ("shortSubsurfaceGain",),
    "longSubsurface": ("longSubsurfaceGain",), "singlescatter": ("singlescatterGain",),
    "refraction": ("refractionGain",), "glass": ("refractionGain", "reflectionGain"), "glow": ("glowGain",),
}
_NO_COUNTERPART = {  # name -> (default, what to call it)
    "diffuseExponent": (1.0, "diffuse falloff exponent"), "subsurfacePostTint": (1.0, "subsurface tint"),
    "irradianceTint": (1.0, "irradiance tint"), "specularEnergyCompensation": (0.0, "specular energy compensation"),
    "shadowColor": (0.0, "shadow colour"),
}
_DISNEY = {
    "baseColor": (0.18,) * 3, "emitColor": (0.0,) * 3, "metallic": 0.0, "specularTint": 0.0, "roughness": 0.25,
    "anisotropic": 0.0, "ior": 1.5, "specReflectScale": 1.0, "clearcoat": 0.0, "clearcoatGloss": 1.0,
    "sheen": 0.0, "sheenTint": 0.5, "diffTrans": 0.0, "specTrans": 0.0, "isThin": 0,
    "transColor": (1.0,) * 3, "transDistance": 0.0, "subsurface": 0.0, "subsurfaceColor": (0.0,) * 3,
    "presence": 1.0,
}


def _lum(c) -> float:
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _times(c, k: float) -> tuple:
    return tuple(v * k for v in c)


def _plus(*colours) -> tuple:
    return tuple(map(sum, zip(*colours)))


def _grey(c) -> bool:
    return max(c) - min(c) <= 0.02 * max(1.0, max(c))


def facing(ior: float, k: float = 0.0) -> float:
    """How much a surface reflects facing the camera, from its index and extinction."""
    return ((ior - 1.0) ** 2 + k * k) / ((ior + 1.0) ** 2 + k * k)


class _Reader:
    """A RenderMan shader's inputs, each falling back to RenderMan's default."""

    def __init__(self, shader, defaults: dict, tc: Usd.TimeCode):
        self.shader, self.defaults, self.tc = shader, defaults, tc
        self.asides: list[str] = []    # what the last image() loses on the way
        self.files: list[Path] = []    # the files the last image() found, usable or not
        self.placed: set[str] = set()  # inputs whose pattern was put in the file, or said to be lost

    def __call__(self, name: str):
        rest = self.defaults[name]
        value = input_value(self.shader.GetInput(name), self.tc)
        if value is None:
            return rest
        if isinstance(rest, tuple):
            return tuple(max(0.0, float(c)) for c in value)
        return type(rest)(value)

    def driver(self, name: str):
        """The nodes that feed an input, nearest first. A value passed through the material's own
        interface is not a driver: input_value() reads it."""
        inp = self.shader.GetInput(name)
        return upstream(inp) if inp and inp.HasConnectedSource() else []

    def changed(self, node, name: str, rest) -> bool:
        """True when an input of a pattern node has a value that is not its default."""
        value = input_value(node.GetInput(name), self.tc)
        if value is None:
            return False
        if isinstance(value, str) or isinstance(rest, str):
            return str(value) != str(rest)
        return any(abs(float(c) - rest) > 1e-6 for c in (value if hasattr(value, "__len__") else [value]))

    def image(self, name: str) -> tuple[MapRef | None, str]:
        """(the image an input is wired to, why it cannot be used)."""
        nodes = self.driver(name)
        self.placed.add(name)
        self.asides, self.files = [], []
        if not nodes:
            return None, ""
        outputs = [a.GetName().rpartition(":")[2] for a in self.shader.GetInput(name).GetValueProducingAttributes()]
        path, uv, wrap = None, None, ("repeat", "repeat")
        for node in nodes:
            kind = str(node.GetShaderId() or node.GetPrim().GetName())
            if kind in ("PxrTexture", "PxrNormalMap", "UsdUVTexture") and path is None:
                path, why = self._file(node, kind)
                if not why and kind != "UsdUVTexture":
                    wrap, why = self._settings(node, kind, outputs)
            elif kind == "PxrManifold2D":
                uv, why = self._placement(node)
            else:
                why = "" if kind.startswith("UsdPrimvarReader") else f"driven by {kind}"
            if why:
                return None, f"{name}, {why}"
        if path is None:
            return None, f"{name}, driven by {nodes[0].GetShaderId() or 'a node'}"
        output = outputs[0] if outputs else ""
        if output and output not in _CHANNELS:
            return None, f"{name}, from the {output} output of a texture"
        channel = _CHANNELS.get(output, "rgb" if isinstance(self.defaults.get(name, ()), tuple) else "r")
        return MapRef(path, channel, uv, wrap), ""

    def _file(self, node, kind: str):
        source = node.GetInput("file" if kind == "UsdUVTexture" else "filename")
        value = input_value(source, self.tc) if source else None
        text = getattr(value, "path", value) or ""
        if not text:
            return None, f"from a {kind} with no file"
        if _TILES.search(text):
            for spec in source.GetAttr().GetPropertyStack(self.tc)[:1] if "<UDIM>" in text else ():
                self.files = [Path(tile) for tile, _ in UsdShade.UdimUtils.ResolveUdimTilePaths(text, spec.layer)
                              if Path(tile).suffix.lower() in IMAGE_TYPES][:_MOST_TILES]
            return None, "from UDIM tiles"
        suffix = "." + text.rpartition(".")[2].lower()
        if suffix not in IMAGE_TYPES:
            return None, f"from a {suffix} texture"
        path = resolve_asset(source.GetAttr(), value, self.tc) if hasattr(value, "path") else None
        if path is None or not path.is_file():
            return None, "from a texture that was not found"
        self.files = [path]
        return path, ""

    def _settings(self, node, kind: str, outputs):
        """(wrap, why the image cannot be used), from a PxrTexture's or PxrNormalMap's own inputs."""
        wrap, breaks, loses = ("repeat", "repeat"), _IMAGE_BREAKS[kind], _IMAGE_LOSES[kind]
        for n, (rest, why) in breaks.items():
            if self.changed(node, n, rest):
                return wrap, why
        if "resultA" in outputs and (self.changed(node, "alphaScale", 1) or self.changed(node, "alphaOffset", 0)):
            return wrap, "from a texture that is graded in its node"
        if input_value(node.GetInput("orientation"), self.tc) == _DIRECTX:
            return wrap, "from a DirectX normal map; glTF needs its green channel flipped"
        modes = []
        for n in ("swrap", "twrap"):
            mode = str(input_value(node.GetInput(n), self.tc) or "default")
            modes.append("clamp" if mode == "clamp" else "repeat")
            if mode not in ("default", "periodic", "clamp"):
                self.asides.append(f"{mode} outside the texture")
        self.asides += [words for n, (rest, words) in loses.items() if self.changed(node, n, rest)]
        for inp in node.GetInputs():
            n = inp.GetBaseName()
            if n not in breaks and n not in loses and n not in _IMAGE_READ | _FETCH_ONLY and inp.GetAttr().HasAuthoredValue():
                self.asides.append(f"{n} on {kind}")
        return tuple(modes), ""

    def _placement(self, node):
        """(the UV set, why the texture cannot be placed), from a PxrManifold2D."""
        on = input_value(node.GetInput("enableTransforms"), self.tc)
        if (on is None or int(on)) and any(self.changed(node, n, rest) for n, rest in _PLACES.items()):
            return None, "from a texture that is moved or tiled"
        if self.changed(node, "invertS", 0) or self.changed(node, "invertT", 1):
            return None, "from a texture placed back to front or upside down"
        known = {"enableTransforms", "invertS", "invertT", "name_uvSet", *_PLACES, *_NO_MOVE}
        random = self.changed(node, "randomize", 0)  # the switch for rAngleMax, the seeds and the rest
        warp = node.GetInput("warp")
        if not (warp and (warp.HasConnectedSource() or self.changed(node, "warp", 0))):
            known.add("warpAmount")  # how much of the warp: with none, nothing
        for inp in node.GetInputs():
            n = inp.GetBaseName()
            if not random and _RANDOM.match(n):
                continue
            # randomize, warp, primvarS and what a later version adds: each moves the texture
            if n not in known and (inp.HasConnectedSource() or self.changed(node, n, "" if isinstance(
                    input_value(inp, self.tc), str) else 0)):
                return None, f"from a texture placed by {n}"
        return str(input_value(node.GetInput("name_uvSet"), self.tc) or "") or None, ""

    def flat(self, name: str) -> tuple[tuple | None, str]:
        """(one colour for an image that cannot go in, where it came from), after image(name) said why.
        None is the value the input has without its wire: the artist's own, or RenderMan's default."""
        colours = [c for c in map(images.average, self.files) if c]
        if colours:
            return tuple(sum(c) / len(colours) for c in zip(*colours)), "its average colour is used"
        authored = attr_value(self.shader.GetInput(name).GetAttr(), self.tc) is not None
        plain = " so it is flat grey" if _grey(self(name)) and max(self(name)) < 0.95 else ""
        return None, ("the flat value under it is used" if authored else "RenderMan's default is used") + ("," + plain if plain else "")

    def linearized(self, name: str) -> bool:
        """True when RenderMan turns this image from sRGB to linear itself. A UsdUVTexture is left alone."""
        for node in self.driver(name):
            if str(node.GetShaderId() or "") == "PxrTexture":
                return bool(int(input_value(node.GetInput("linearize"), self.tc) or 0))
        return False


def _put(look: Surface, read: _Reader, name: str, slot: str, matters: bool = True) -> bool:
    """Give a slot the image behind an input. An input that cannot be read is lost, and blocks when it matters."""
    ref, why = read.image(name)
    if ref and slot in ("color", "emissive") and ref.channel != "rgb":
        ref, why = None, f"{name}, from one channel of a texture"
    if ref:
        look.maps[slot] = ref
        look.lost += read.asides
        if slot in ("color", "emissive"):
            if not read.linearized(name):
                look.approx.append(f"{name}: its image is read as sRGB")
        elif read.linearized(name):
            look.lost.append(f"linearize on the {name} texture")
    elif why:
        look.lost.append(why)
        if matters:
            look.blocked.append(why)
    return ref is not None


def _flat_colour(look: Surface, read: _Reader, name: str, gain: float) -> None:
    """The main colour when its image or pattern stays behind."""
    if not read.driver(name):
        return
    colour, words = read.flat(name)
    if colour:
        look.base = tuple(clamp01(c * gain) for c in colour)
    look.lost = [f"{why} ({words})" if why.startswith(f"{name}, ") else why for why in look.lost]


def _belongs(name: str, lobes) -> bool:
    """True for specularRoughness and the lobe "specular"."""
    return any(name.startswith(lobe) and name[len(lobe):len(lobe) + 1].isupper() for lobe in lobes)


def _unread(look: Surface, read: _Reader, off=()) -> None:
    """Every other wired input. The file gets the flat value under the wire, so the report names the pattern.
    An input of a lobe that is off is not worth a line."""
    for inp in read.shader.GetInputs():
        name = inp.GetBaseName()
        if name not in read.placed and not _belongs(name, off) and read.driver(name):
            look.lost.append(f"the pattern on {name}")


def _tweaked(look: Surface, read: _Reader, off=()) -> None:
    """Values that change the picture and have no counterpart at all."""
    for name, (rest, words) in _NO_COUNTERPART.items():
        value = input_value(read.shader.GetInput(name), read.tc)
        if value is None or _belongs(name, off):
            continue
        if any(abs(float(c) - rest) > 1e-4 for c in (value if hasattr(value, "__len__") else [value])):
            look.lost.append(words)


def _specular(read: _Reader, lobe: str) -> dict | None:
    """What a specular lobe reflects facing the camera (f0) and at the edge (f90). None when it is off."""
    edge = read(f"{lobe}EdgeColor")
    if read(f"{lobe}FresnelMode"):  # physical: the edge colour is the lobe's weight
        f0 = tuple(facing(n, k) * w for n, k, w in zip(read(f"{lobe}Ior"), read(f"{lobe}ExtinctionCoeff"), edge))
        shape = 5.0
    else:
        f0, shape = read(f"{lobe}FaceColor"), read(f"{lobe}FresnelShape")
    if max(*f0, *edge) <= OFF:
        return None
    return {"name": lobe, "f0": f0, "f90": edge, "rough": clamp01(read(f"{lobe}Roughness")), "shape": shape}


_WORDS = {"specular": "primary specular", "roughSpecular": "rough specular", "clearcoat": "clear coat",
          "glass": "glass reflection"}


def _coat(look: Surface, lobe: dict) -> None:
    """glTF's clear coat reflects 4% facing and all of it at the edge, times one amount."""
    peak, facing_ = max(lobe["f90"]), max(lobe["f0"])
    look.coat = clamp01(peak if peak > OFF else facing_ / DIELECTRIC)
    look.coat_rough = lobe["rough"]
    words = _WORDS[lobe["name"]]
    if not (_grey(lobe["f0"]) and _grey(lobe["f90"])):
        look.lost.append(f"{words} colour")
    if abs(facing_ - DIELECTRIC * look.coat) > 0.02:
        look.approx.append(f"{words}: facing the camera it reflects {100 * DIELECTRIC * look.coat:.0f}%, not {100 * facing_:.0f}%")
    if abs(lobe["shape"] - 5.0) > 1e-3:
        look.lost.append(f"{words} Fresnel exponent")


def _dielectric(look: Surface, lobe: dict) -> None:
    """Any facing and edge reflection, through glTF's specular amount and colour at ior 1.5."""
    f0, f90 = lobe["f0"], lobe["f90"]
    look.rough = lobe["rough"]
    look.specular = clamp01(max(*f0, *f90))
    look.specular_color = tuple(clamp01(c) / (DIELECTRIC * look.specular) for c in f0)
    words = _WORDS[lobe["name"]]
    if not _grey(f90):
        look.lost.append(f"{words} edge colour")
    elif max(f90) < max(f0) - 0.02:
        look.approx.append(f"{words}: the edge is as bright as the face")
    if abs(lobe["shape"] - 5.0) > 1e-3:
        look.lost.append(f"{words} Fresnel exponent")


def _paint(look: Surface, paint, clear, clear_first: bool) -> None:
    """One colour and one transmission amount that give both the diffuse and the refracted light."""
    total = _plus(paint, clear)
    look.base = tuple(clamp01(c) for c in total)
    look.transmission = clamp01(_lum(clear) / _lum(total)) if _lum(total) > OFF else float(clear_first)
    if max(total) > 1.0 + 1e-3:
        look.approx.append("diffuse and refraction add up to more light than arrives, so they are held at 100%")
    if look.transmission > 0.02 and _lum(paint) > 0.02:
        look.approx.append("diffuse and glass share one colour")


def _pxr_surface(read: _Reader, shader, look: Surface) -> None:
    layered = shader.GetInput("inputMaterial")
    if layered and layered.HasConnectedSource():
        node = next(iter(upstream(layered)), None)
        look.blocked.append(f"layers, from {node.GetShaderId() or node.GetPrim().GetName()}" if node else "layers")
        look.lost.append(look.blocked[-1])

    # Light that scatters. Scattering under the skin has the same total colour as paint; only its softness is lost.
    paint = _times(read("diffuseColor"), read("diffuseGain"))
    skin = _times(read("subsurfaceColor"), read("subsurfaceGain"))
    if read("subsurfaceType") == 2:
        skin = _plus(skin, _times(read("shortSubsurfaceColor"), read("shortSubsurfaceGain")),
                     _times(read("longSubsurfaceColor"), read("longSubsurfaceGain")))
    if _lum(skin) > OFF:
        look.approx.append("subsurface: its colour as plain diffuse, without the soft glow")
    if read("singlescatterGain") > OFF:
        look.lost.append("single scatter")
    if read("diffuseDoubleSided") and read("diffuseTransmitGain") > OFF:
        look.lost.append("diffuse transmission")
    look.diffuse_rough = clamp01(read("diffuseRoughness"))

    glass = read("refractionGain") > OFF or bool(read.driver("refractionGain"))
    clear = _times(read("refractionColor"), read("refractionGain")) if glass else (0.0,) * 3
    lobes = [lobe for lobe in (_specular(read, "specular"), _specular(read, "roughSpecular")) if lobe]
    coat = _specular(read, "clearcoat")
    if coat and read("clearcoatThickness") > OFF:
        look.lost.append("clear coat absorption")
    _paint(look, _plus(paint, skin), clear, glass)

    if glass:
        look.ior = max(1.0, read("glassIor"))
        reflect = 0.0 if read("ignoreFresnel") else clamp01(read("reflectionGain"))
        sharp, frost = clamp01(read("glassRoughness")), read("glassRefractionRoughness")
        look.rough, look.specular = clamp01(frost) if frost >= 0.0 else sharp, reflect
        if abs(look.rough - sharp) > 0.01 and reflect > OFF:  # one roughness each way: the reflection moves to the coat
            f0 = facing(look.ior) * reflect
            if coat:
                look.approx.append(f"glass reflection: as rough as the refraction ({look.rough:g}, not {sharp:g})")
            else:
                coat = {"name": "glass", "f0": (f0,) * 3, "f90": (reflect,) * 3, "rough": sharp, "shape": 5.0}
                look.specular = 0.0
        if "glassRefraction2Blend" in read.defaults and read("glassRefraction2Blend") > OFF and read("glassRefraction2Roughness") > OFF:
            look.lost.append("second refraction roughness")
        if read("glassAnisotropy"):
            look.lost.append("glass anisotropy")
        look.thin = bool(read("thinGlass"))
        fog = read("extinction")
        if max(fog) > OFF and not look.thin:
            look.fade_distance = 1.0 / max(fog)
            look.fade_color = tuple(math.exp(-c / max(fog)) for c in fog)
            if max(read("ssAlbedo")) > OFF:
                look.lost.append("light scattered by the fog inside")
        if max(read("volumeGlow")) > OFF:
            look.lost.append("volume glow")
        for lobe in sorted(lobes, key=lambda o: o["rough"]):
            if coat is None:
                coat = lobe
                look.approx.append(f"{_WORDS[lobe['name']]} on the glass: as a clear coat")
            else:
                look.lost.append(_WORDS[lobe["name"]])
    else:
        if read("reflectionGain") > OFF:
            f0 = facing(max(1.0, read("glassIor"))) * read("reflectionGain")
            lobes.append({"name": "glass", "f0": (f0,) * 3, "f90": (read("reflectionGain"),) * 3,
                          "rough": clamp01(read("glassRoughness")), "shape": 5.0})
        lobes.sort(key=lambda o: _lum(o["f0"]) + 0.05 * _lum(o["f90"]), reverse=True)
        if not lobes:
            look.specular = 0.0
        else:
            main, *rest = lobes
            for lobe in rest:
                if coat is None and max(lobe["f0"]) <= 0.1 and lobe["rough"] <= main["rough"]:
                    coat = lobe
                    look.approx.append(f"{_WORDS[lobe['name']]}: as a clear coat")
                else:
                    look.lost.append(_WORDS[lobe["name"]])
            if max(main["f0"]) > 0.1 and _lum(look.base) < 0.005 and not read.driver("diffuseColor"):
                look.base, look.metal, look.rough = tuple(map(clamp01, main["f0"])), 1.0, main["rough"]
                if not _grey(main["f90"]) or max(main["f90"]) < 0.9:
                    look.approx.append(f"{_WORDS[main['name']]}: its edge goes to white, as metal does")
            else:
                _dielectric(look, main)
            if main["name"] != "glass" and read(f"{main['name']}Anisotropy"):
                look.lost.append("anisotropy")
            if main["name"] != "glass" and not read(f"{main['name']}ModelType"):
                look.approx.append("highlight: Beckmann drawn as GGX, so it falls off more softly")
    if coat:
        _coat(look, coat)

    film = max(read("iridescenceFaceGain"), read("iridescenceEdgeGain"))
    if film > OFF and read("iridescenceMode") == 1:
        look.film, look.film_thickness = clamp01(film), read("iridescenceThickness")
        look.film_ior = max(1.0, sum(read("specularIor")) / 3)
        if look.specular < OFF and not look.metal:
            look.specular, look.rough = clamp01(film), clamp01(read("iridescenceRoughness"))
        look.approx.append("iridescence: over the highlight, not added to it")
    elif film > OFF:
        look.lost.append("artistic iridescence")

    if read("fuzzGain") > OFF:
        look.sheen_color = tuple(clamp01(c) for c in _times(read("fuzzColor"), read("fuzzGain")))
        look.sheen_rough = clamp01(read("fuzzConeAngle") / 32.0)  # Pixar's own ratio, the other way round
        look.approx.append("fuzz: as sheen")

    glow = _times(read("glowColor"), read("glowGain"))
    look.emissive = glow

    # The images. Only the lobe that makes the picture may hold the translation back.
    clearer = look.transmission >= 0.5
    paint_gain, skin_led = read("diffuseGain"), _lum(skin) > _lum(paint)
    if clearer:
        source, gain = "refractionColor", read("refractionGain")
    elif look.metal:
        source, gain = f"{lobes[0]['name']}FaceColor", 1.0
    elif skin_led:
        source, gain = "subsurfaceColor", read("subsurfaceGain")
    else:
        source, gain = "diffuseColor", paint_gain
    if gain > OFF and _put(look, read, source, "color"):
        look.tint = (clamp01(gain),) * 3
        if clearer:
            look.transmission = 1.0
    elif gain > OFF:
        _flat_colour(look, read, source, gain)
    rough = None
    if glass:
        rough = "glassRefractionRoughness" if read.driver("glassRefractionRoughness") else "glassRoughness"
    elif lobes and lobes[0]["name"] != "glass":
        rough = f"{lobes[0]['name']}Roughness"
    if rough:
        _put(look, read, rough, "rough")
    if read("glowGain") > OFF and _put(look, read, "glowColor", "emissive"):
        look.emissive = (read("glowGain"),) * 3
    _normal(look, read, "bumpNormal")
    _presence(look, read)
    on = {lobe: any(max(value if isinstance(value := read(n), tuple) else (value,)) > OFF or read.driver(n) for n in amounts)
          for lobe, amounts in _AMOUNTS.items()}
    off = [lobe for lobe, lit in on.items() if not lit]
    _unread(look, read, off)
    _tweaked(look, read, off)


def _disney(read: _Reader, shader, look: Surface) -> None:
    base = tuple(clamp01(c) for c in read("baseColor"))
    under = clamp01(read("subsurface"))
    if under > OFF:
        base = _plus(_times(base, 1.0 - under), _times(read("subsurfaceColor"), under))
        look.approx.append("subsurface: its colour as plain diffuse, without the soft glow")
    look.base, look.metal = tuple(map(clamp01, base)), clamp01(read("metallic"))
    look.rough, look.ior = clamp01(read("roughness")), max(1.0, read("ior"))
    look.specular = clamp01(read("specReflectScale"))
    tint = clamp01(read("specularTint"))
    if tint > OFF and _lum(base) > OFF:
        look.specular_color = tuple(1.0 - tint + tint * c / _lum(base) for c in base)
    look.transmission, look.thin = clamp01(read("specTrans")), bool(read("isThin"))
    if look.transmission > OFF and read("transDistance") > 0.0 and not look.thin:
        look.fade_distance = read("transDistance")
        look.fade_color = tuple(max(1e-4, clamp01(c)) for c in read("transColor"))
    if read("clearcoat") > OFF:  # Disney's coat is a quarter of a real one at 1
        look.coat = clamp01(0.25 * read("clearcoat"))
        look.coat_rough = math.sqrt(0.1 + (0.001 - 0.1) * clamp01(read("clearcoatGloss")))
    if read("sheen") > OFF:
        mix, lum = clamp01(read("sheenTint")), max(OFF, _lum(base))
        look.sheen_color = tuple(clamp01(read("sheen") * (1.0 - mix + mix * c / lum)) for c in base)
        look.sheen_rough = 0.5
        look.approx.append("sheen: the nearest cloth sheen")
    if read("diffTrans") > OFF:
        look.lost.append("diffuse transmission")
    if read("anisotropic"):
        look.lost.append("anisotropy")
    look.emissive = read("emitColor")
    if not _put(look, read, "baseColor", "color"):
        _flat_colour(look, read, "baseColor", 1.0)
    elif under > OFF:
        look.lost.append("subsurface colour under a texture")
    _put(look, read, "roughness", "rough")
    _put(look, read, "metallic", "metal")
    if _put(look, read, "emitColor", "emissive", matters=False):
        look.emissive = (1.0,) * 3
    _normal(look, read, "bumpNormal")
    _presence(look, read)
    _unread(look, read)


def _normal(look: Surface, read: _Reader, name: str) -> None:
    nodes = read.driver(name)
    if not nodes:
        return
    if str(nodes[0].GetShaderId() or "") != "PxrNormalMap":
        look.lost.append(f"bump, from {nodes[0].GetShaderId() or 'a node'}")
        return
    if int(input_value(nodes[0].GetInput("disable"), read.tc) or 0):
        read.placed.add(name)  # RenderMan does not draw it either, so nothing is lost
        return
    ref, why = read.image(name)
    if not ref:
        look.lost.append(why)
        return
    look.maps["normal"] = MapRef(ref.path, "rgb", ref.uv, ref.wrap)
    look.lost += read.asides


def _presence(look: Surface, read: _Reader) -> None:
    look.opacity = clamp01(read("presence"))
    if _put(look, read, "presence", "opacity", matters=False):
        look.threshold = 0.5  # presence is a cut-out, never a fade


_SHADERS = {"PxrSurface": (_PXR, _pxr_surface), "PxrLayerSurface": (_LAYER, _pxr_surface),
            "PxrDisneyBsdf": (_DISNEY, _disney)}


def renderman_shader(material):
    """The RenderMan surface on a material that this module can translate, or None."""
    if not material:
        return None
    for context in ("ri", UsdShade.Tokens.universalRenderContext):
        source = material.ComputeSurfaceSource(context)[0]
        if source and source.GetPrim().IsValid() and str(source.GetShaderId() or "") in _SHADERS:
            return source
    return None


def translate(material, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> Surface | None:
    shader = renderman_shader(material)
    if shader is None:
        return None
    kind = str(shader.GetShaderId())
    defaults, solve = _SHADERS[kind]
    look = Surface(source=f"RenderMan {kind}")
    solve(_Reader(shader, defaults, tc), shader, look)
    bend = material.GetDisplacementOutput("ri")
    if bend and bend.HasConnectedSource():
        look.lost.append("displacement")
    look.approx, look.lost = list(dict.fromkeys(look.approx)), list(dict.fromkeys(look.lost))
    return look
