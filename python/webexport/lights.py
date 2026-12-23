"""UsdLux lights as the numbers a real-time renderer takes, in metres.

USD gives a light a surface and a radiance. A point light has neither, only an intensity in
candela, so the surface is folded in here: intensity = radiance x the area seen from outside.
Areas are measured in metres, because the writers scale the stage to metres.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from pxr import Gf, Usd, UsdGeom, UsdLux

from .surfaces import attr_value

POINT_TYPES = ("SphereLight", "CylinderLight")
PUNCTUAL = (*POINT_TYPES, "DistantLight")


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
    return lost
