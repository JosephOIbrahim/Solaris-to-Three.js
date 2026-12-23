"""Textures: find the paths a layer authors and the files they mean, flag what no web format
can load, copy.

No conversion in v0.2. Karma's .rat, a .tx mipmap and a UDIM set block every format in
blueprint 4.6, so they are flagged here and never converted. Pure pxr (principle 3).

    paths = authored_paths(layer)             # every asset path in the layer, as written
    where = locate(layer, "./tex/wood.png")   # the file on disk, or None
    kind = flag("./tex/skin.<UDIM>.exr")      # "udim", "texture_format" or None
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from pxr import Ar, Sdf, UsdUtils

HOUDINI_LAYER_INFO = "/HoudiniLayerInfo"  # Houdini session data; never part of a web export
BLOCKED_FORMATS = {".rat": "Karma's mipmapped .rat", ".tx": "a .tx mipmap"}
USD_LAYERS = {".usd", ".usda", ".usdc"}  # layers whose asset paths can be read and rewritten; not .usdz
_UDIM = re.compile(r"<udim>", re.IGNORECASE)


def _read(layer: Sdf.Layer) -> dict[str, None]:
    """The asset paths a layer authors, in order. USD hands each one over once, however often it is used."""
    seen: dict[str, None] = {}

    def visit(path):
        if path:
            seen.setdefault(path)
        return path

    UsdUtils.ModifyAssetPaths(layer, visit, keepEmptyPathsInArrays=True)
    return seen


def session_paths(layer: Sdf.Layer) -> dict[str, None]:
    """The asset paths on Houdini's own prim, such as op: paths, which mean nothing outside its session."""
    if not layer.GetPrimAtPath(HOUDINI_LAYER_INFO):
        return {}
    alone = Sdf.Layer.CreateAnonymous()
    Sdf.CopySpec(layer, HOUDINI_LAYER_INFO, alone, HOUDINI_LAYER_INFO)
    return _read(alone)


def drop_session_data(layer: Sdf.Layer) -> None:
    """Take Houdini's own prim out of a layer that is on its way to the web."""
    if layer.GetPrimAtPath(HOUDINI_LAYER_INFO):
        edit = Sdf.BatchNamespaceEdit()
        edit.Add(HOUDINI_LAYER_INFO, Sdf.Path.emptyPath)
        layer.Apply(edit)


def authored_paths(layer: Sdf.Layer) -> list[str]:
    """Every asset path a layer authors, as written, each once: sublayers, references and payloads
    in every variant, attribute values and time samples, metadata. Houdini's own prim is left out: it
    is not exported. Reads only: ModifyAssetPaths with an identity function edits nothing, and an edit
    would be undone from disk and reported."""
    was_dirty = layer.dirty
    seen = _read(layer)
    if layer.dirty and not was_dirty:  # never expected; never leave a source layer edited
        layer.Reload(force=True)
        raise RuntimeError(f"reading asset paths edited {layer.identifier}; it was reloaded from disk")
    if session_paths(layer):  # the scene may use one of them too, so read the layer again without the prim
        scene = Sdf.Layer.CreateAnonymous()
        scene.TransferContent(layer)
        drop_session_data(scene)
        seen = _read(scene)
    return list(seen)


def is_udim(path: str) -> bool:
    """True for a UDIM pattern such as skin.<UDIM>.exr. Read from the authored string: the
    tiles of a pattern can all resolve, so resolution alone never shows it."""
    return bool(_UDIM.search(path))


def flag(path: str) -> str | None:
    """Why no web format can load this texture: "udim", "texture_format", or None."""
    inner = path
    while inner and Ar.IsPackageRelativePath(inner):
        _, inner = Ar.SplitPackageRelativePathOuter(inner)
    if is_udim(inner):
        return "udim"
    if os.path.splitext(inner)[1].lower() in BLOCKED_FORMATS:
        return "texture_format"
    return None


def anchor(layer: Sdf.Layer, path: str) -> str:
    """Where an authored path points, read from the layer that authors it. "./" and "../" anchor
    to the layer's folder; a bare "tex/a.png" does too when the file is there, as USD resolves it."""
    return Sdf.ComputeAssetPathRelativeToLayer(layer, path)


def locate(layer: Sdf.Layer, path: str) -> str | None:
    """The real file on disk an authored path means, or None when USD can't resolve it."""
    resolved = str(Ar.GetResolver().Resolve(anchor(layer, path)))
    return os.path.realpath(resolved) if resolved else None


def copy(src: str | Path, dst: str | Path) -> int:
    """Copy one file, making its folder. Returns the bytes written."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    os.chmod(dst, dst.stat().st_mode | 0o200)
    return dst.stat().st_size
