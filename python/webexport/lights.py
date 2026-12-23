"""UsdLux lights as the numbers a real-time renderer takes, in metres.

USD gives a light a surface and a radiance. A point light has neither, only an intensity in
candela, so the surface is folded in here: intensity = radiance x the area seen from outside.
Areas are measured in metres, because the writers scale the stage to metres.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from pxr import Gf, Usd, UsdGeom, UsdLux

from .surfaces import attr_value, resolve_asset

POINT_TYPES = ("SphereLight", "CylinderLight")
PUNCTUAL = (*POINT_TYPES, "DistantLight")
AREA = ("RectLight", "DiskLight")          # drawn by the exported three.js page, not by glTF
DOMES = ("DomeLight", "DomeLight_1")
SKY_IMAGES = (".hdr", ".exr", ".png", ".jpg", ".jpeg")


@dataclass
class Light:
    kind: str
    color: tuple[float, float, float]  # 0 to 1; anything brighter is moved into the strength
    strength: float                    # intensity x 2^exposure, in USD's units
    normalize: bool
    scale: tuple[float, float, float]  # world scale of the prim, stage units to metres included
    cone: tuple[float, float] | None   # (inner, outer) half angles in radians, when shaped


def is_light(prim) -> bool:
    return prim.HasAPI(UsdLux.LightAPI) or prim.GetTypeName().endswith("Light")


def _read(prim, name: str, fallback, tc):
    value = attr_value(prim.GetAttribute("inputs:" + name), tc)
    return fallback if value is None else value


def read_light(prim, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> Light:
    color = [max(0.0, float(c)) for c in _read(prim, "color", (1, 1, 1), tc)]
    if _read(prim, "enableColorTemperature", False, tc):
        tint = UsdLux.BlackbodyTemperatureAsRgb(float(_read(prim, "colorTemperature", 6500.0, tc)))
        color = [c * float(t) for c, t in zip(color, tint)]
    strength = max(0.0, float(_read(prim, "intensity", 1.0, tc))) * 2.0 ** float(_read(prim, "exposure", 0.0, tc))
    peak = max(color)
    if peak > 1.0:
        color, strength = [c / peak for c in color], strength * peak
    metres = _metres(prim)
    world = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(tc)
    scale = tuple(Gf.Vec3d(*list(world.GetRow(i))[:3]).GetLength() * metres for i in range(3))
    angle = float(_read(prim, "shaping:cone:angle", 90.0, tc))
    cone = None
    if angle < 90.0:
        outer = math.radians(max(angle, 0.01))
        softness = min(1.0, max(0.0, float(_read(prim, "shaping:cone:softness", 0.0, tc))))
        cone = (min(outer * (1.0 - softness), outer * 0.999), outer)
    return Light(prim.GetTypeName(), tuple(color), strength, bool(_read(prim, "normalize", False, tc)), scale, cone)


def punctual_intensity(prim, light: Light, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> float:
    """Candela for a point or spot light, lux for a distant one."""
    if light.kind == "DistantLight":
        half = min(math.radians(float(_read(prim, "angle", 0.53, tc))) / 2.0, math.pi / 2)
        size = math.pi * math.sin(half) ** 2
        return light.strength if light.normalize or size == 0.0 else light.strength * size
    metres = _metres(prim)
    unit_area = metres * metres
    if _read(prim, "treatAsPoint", False, tc):
        return light.strength * unit_area
    if light.kind == "SphereLight":
        if light.normalize:
            return light.strength / 4.0 * unit_area
        return light.strength * math.pi * (float(_read(prim, "radius", 0.5, tc)) * max(light.scale)) ** 2
    if light.normalize:
        return light.strength / math.pi * unit_area
    radius = float(_read(prim, "radius", 0.5, tc)) * max(light.scale[1:])  # a cylinder runs along X
    return light.strength * 2.0 * radius * float(_read(prim, "length", 1.0, tc)) * light.scale[0]


def casts_shadow(prim, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> bool:
    return bool(_read(prim, "shadow:enable", True, tc))


def area_light(prim, light: Light, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> dict:
    """A rect or disk light as three's RectAreaLight takes it: radiance, and a size in metres."""
    if light.kind == "DiskLight":  # a square of the same area
        side = float(_read(prim, "radius", 0.5, tc)) * math.sqrt(math.pi)
        width = height = side
    else:
        width, height = (float(_read(prim, name, 1.0, tc)) for name in ("width", "height"))
    width, height = width * light.scale[0], height * light.scale[1]
    radiance = light.strength
    if light.normalize:  # USD divides by the area in stage units
        radiance /= max(width * height / _metres(prim) ** 2, 1e-12)
    return {"type": "rect", "color": list(light.color), "radiance": radiance, "width": width, "height": height}


def sky_image(prim, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> tuple[Path | None, str]:
    """(the dome's image, why it cannot be used). Both empty for a dome of one even colour."""
    attr = prim.GetAttribute("inputs:texture:file")
    asset = attr_value(attr, tc)
    if not getattr(asset, "path", None):
        return None, ""
    path = resolve_asset(attr, asset, tc)
    if path is None or path.suffix.lower() not in SKY_IMAGES:
        return None, "convert the image to .hdr or .exr"
    if not path.is_file():
        return None, "put the image where the stage points"
    if str(_read(prim, "texture:format", "automatic", tc)) not in ("automatic", "latlong"):
        return None, "convert the image to a latlong"
    return path, ""


def sky_rotation(prim, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> Gf.Matrix4d:
    """The dome's world transform, with the pole axis of DomeLight_1 folded in."""
    world = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(tc)
    if prim.GetTypeName() == "DomeLight_1":
        pole = str(attr_value(prim.GetAttribute("poleAxis"), tc) or "scene")
        if pole == "Z" or (pole == "scene" and UsdGeom.GetStageUpAxis(prim.GetStage()) == UsdGeom.Tokens.z):
            world = Gf.Matrix4d().SetRotate(Gf.Rotation(Gf.Vec3d(1, 0, 0), 90.0)) * world
    return world


def _metres(prim) -> float:
    stage = prim.GetStage()
    return float(UsdGeom.GetStageMetersPerUnit(stage)) if stage.HasAuthoredMetadata("metersPerUnit") else 1.0


def lost_shaping(prim, spots: bool, tc: Usd.TimeCode = Usd.TimeCode.Default()) -> list[str]:
    """The shaping a punctual light cannot take. spots: the format has a spot light."""
    lost = []
    if float(_read(prim, "shaping:focus", 0.0, tc)) > 0.0:
        lost.append("focus")
    if getattr(_read(prim, "shaping:ies:file", None, tc), "path", None):
        lost.append("IES profile")
    if getattr(_read(prim, "texture:file", None, tc), "path", None) and not prim.GetTypeName().startswith("Dome"):
        lost.append("light texture")
    if not spots and float(_read(prim, "shaping:cone:angle", 90.0, tc)) < 90.0:
        lost.append("cone")
    if UsdLux.LightAPI(prim).GetFiltersRel().GetTargets():
        lost.append("light filter")
    return lost


def _chosen(links) -> bool:
    """True when a collection holds some of the stage and not all of it."""
    expression = links.GetMembershipExpressionAttr().Get() if hasattr(links, "GetMembershipExpressionAttr") else None
    return bool(links.GetIncludeRootAttr().Get() is False or links.GetExcludesRel().GetTargets()
                or (expression and not expression.IsEmpty()))


def links_light(prim) -> bool:
    """True when the light shines on some objects and not others."""
    return bool(prim and prim.HasAPI(UsdLux.LightAPI) and _chosen(UsdLux.LightAPI(prim).GetLightLinkCollectionAPI()))


def links_shadow(prim) -> bool:
    """True when some objects cast this light's shadow and others don't."""
    return bool(prim and prim.HasAPI(UsdLux.LightAPI) and _chosen(UsdLux.LightAPI(prim).GetShadowLinkCollectionAPI()))


def light_linked(prim) -> bool:
    """True when the light, or its shadow, is linked to some objects and not others."""
    return links_light(prim) or links_shadow(prim)


def link_targets(prim) -> list:
    """The paths a light's link names one by one."""
    links = UsdLux.LightAPI(prim).GetLightLinkCollectionAPI()
    return [*links.GetIncludesRel().GetTargets(), *links.GetExcludesRel().GetTargets()]


def link_queries(stage, lights) -> dict:
    """light path -> (its number in the file, what answers IsPathIncluded), for each linked light."""
    linked = [light.path for light in lights if links_light(stage.GetPrimAtPath(light.path))]
    return {path: (n, UsdLux.LightAPI(stage.GetPrimAtPath(path)).GetLightLinkCollectionAPI().ComputeMembershipQuery())
            for n, path in enumerate(linked)}
