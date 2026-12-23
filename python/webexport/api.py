"""The one door into the Web Export core. The HDA, the terminal and Synapse all call this.

    from webexport.api import check, export
    reports = check(stage, ["usd_folder"])                       # the LossReports, nothing written
    results = export(stage, ["usd_folder"], "D:/web/hero", None)  # list[ExportResult]

export() reads the stage once (inventory.gather), builds every format's LossReport, and only then
runs the writers (principle 1). A report with any "blocks" item writes nothing for that format:
its ExportResult has no files, 0 bytes, validated False, and the report says why.

Every report is built before the first writer runs: a writer that reads variants by selecting
them (glTF and X3D both round-trip the selection while they read) can leave the source root
layer dirty, and a report built after that would wrongly call the stage unsaved.

An anonymous root layer (a Houdini LOP stage) is flattened and staged to a temporary file first,
because the writer plans from files on disk; see _materialized().

Every format writes into out_dir itself; each writer owns its own entry file. The USD folder is
the whole folder. settings=None keeps the stage's own /WebSettings, or the defaults.

Pure pxr (principle 3): no Houdini here; hou_node.py calls this.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from pxr import Sdf, Usd, UsdUtils, Vt

from .inventory import ONE_FRAME, _norm, gather, inside, one_frame_only
from .profiles.gltf import GltfProfile
from .profiles.usd_folder import UsdFolderProfile
from .profiles.usdz import UsdzProfile
from .profiles.x3d import X3dProfile
from .progress import Cancelled, finish_first, step, tick
from .report import LossItem, LossReport
from .settings import WebSettings, read_settings
from .validate import web_census
from .writers.base import ExportResult
from .writers.gltf import GltfWriter
from .writers.page import page_file
from .writers.usd_folder import UsdFolderWriter
from .writers.usdz import UsdzWriter
from .writers.x3d import X3dWriter

FORMATS = ("usd_folder", "gltf", "x3d", "usdz")  # splats after that.
LABELS = {"usd_folder": "USD Folder", "gltf": "glTF", "x3d": "X3D", "usdz": "USDZ"}  # as the artist reads them
REPO = Path(__file__).resolve().parents[2]
PORT = 5180  # server/serve.mjs
HOUDINI_LAYER_INFO = "/HoudiniLayerInfo"  # Houdini session data; never part of a web export
PREVIEW_MISSING = "no preview: only an export under stages/ is served"
PREVIEW_FIX = "export under stages/ to get a preview link"


def _formats(formats) -> list[str]:
    formats = [formats] if isinstance(formats, str) else list(formats)
    unknown = [f for f in formats if f not in FORMATS]
    if unknown:
        raise ValueError(f"unknown format(s) {unknown}; this version writes {list(FORMATS)}")
    return formats


def _stage_name(stage: Usd.Stage, ext: str = ".usda") -> str:
    """The file name for a flattened anonymous root: the default prim's name, else "stage"."""
    default = stage.GetDefaultPrim()
    return f"{default.GetName()}{ext}" if default else f"stage{ext}"


@contextmanager
def _materialized(stage: Usd.Stage, text: bool) -> Iterator[Usd.Stage]:
    """The stage itself, or a file-backed copy when its root layer is anonymous.

    A Houdini LOP stage's root layer is in memory, and the USD-folder writer plans from files on
    disk. FlattenLayerStack merges the root and every sublayer (the LOP session, viewport, purpose
    and solos layers included) and anchors file-relative asset paths to the files they resolve to,
    so the writer can copy them in. A path relative to an anonymous layer has no folder to anchor
    to; it stays relative and the writer reports it missing, never silently dropped.

    /HoudiniLayerInfo is stripped: it is Houdini's, and it stays out of what is written. The
    temporary folder is removed when the caller is done; nothing is written to the export folder
    before the report says it may be (principle 1).

    text: the copy becomes the exported root layer, which is a .usda. Otherwise it is binary: a shot of
    1,600 meshes took 45 seconds to write and read back as 1.1 GB of text, and 3 as binary.
    """
    if not stage.GetRootLayer().anonymous:
        yield stage
        return
    step("Reading the stage")  # one long call into USD: a stop waits for it
    tmp = Path(tempfile.mkdtemp(prefix="webexport_lop_"))
    try:
        flat = UsdUtils.FlattenLayerStack(stage)
        tick(0)
        if flat.GetPrimAtPath(HOUDINI_LAYER_INFO):  # before the write: afterwards means writing it all again
            strip = Sdf.BatchNamespaceEdit()
            strip.Add(HOUDINI_LAYER_INFO, Sdf.Path.emptyPath)
            flat.Apply(strip)
        staged = tmp / _stage_name(stage, ".usda" if text else ".usdc")
        flat.Export(str(staged))
        tick(0)
        live = Usd.Stage.Open(str(staged))
        _state_range(live)
        live.GetRootLayer().Save()
        live.GetSessionLayer().customLayerData = {ONE_FRAME: Vt.StringArray(one_frame_only(stage))}
        yield live
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _state_range(stage: Usd.Stage) -> None:
    """Write the first and last sampled frame as the stage's range, when it states none.

    Solaris states none, and a USD player given no range holds the first frame, samples or not.
    """
    if stage.HasAuthoredTimeCodeRange():
        return
    sampled = [times for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies())
               for times in (attr.GetTimeSamples() for attr in prim.GetAuthoredAttributes()) if times]
    if sampled:
        start, end = min(t[0] for t in sampled), max(t[-1] for t in sampled)
        if end > start:
            stage.SetStartTimeCode(start)
            stage.SetEndTimeCode(end)


def _with_items(report: LossReport, items: list[LossItem]) -> LossReport:
    """A copy of report with items added, its verdict recomputed by the rule."""
    return LossReport.from_items(report.format, list(report.items) + list(items), jev_note=report.jev_note)


def _assess(stage: Usd.Stage, fmt: str, facts, jev_on: bool):
    """(report, writer) for one format, the report built before the writer exists."""
    if fmt == "x3d":
        profile = X3dProfile(facts.inventory, stage=stage)
        report = LossReport.from_items(fmt, profile.assess(facts.inventory))
        return report, X3dWriter(report=report, root=stage.GetRootLayer().identifier)
    if fmt == "gltf":
        profile = GltfProfile(facts.inventory, stage=stage)
        report = LossReport.from_items(fmt, profile.assess(facts.inventory))
        return report, GltfWriter(report=report, root=stage.GetRootLayer().identifier)
    if fmt == "usd_folder":
        profile = UsdFolderProfile(stage=stage, facts=facts, jev_on=jev_on)
        report = LossReport.from_items(fmt, profile.assess(facts.inventory), jev_note=profile.jev_note)
        writer = UsdFolderWriter(report=report, plan=profile.plan, root=stage.GetRootLayer().identifier)
        return report, writer
    if fmt == "usdz":
        profile = UsdzProfile(stage=stage, facts=facts, jev_on=jev_on)
        report = LossReport.from_items(fmt, profile.assess(facts.inventory), jev_note=profile.jev_note)
        writer = UsdzWriter(report=report, plan=profile.plan, folder_report=profile.folder_report,
                            root=stage.GetRootLayer().identifier)
        return report, writer
    raise ValueError(f"unknown format {fmt!r}")


def _assess_all(stage: Usd.Stage, formats, jev_on: bool, share: float):
    """(facts, one (report, writer) per format). share: how much of the whole run this is, for progress."""
    step("Looking through the scene", 0.1 * share)
    facts = gather(stage, track_types=web_census.UNTESTED_TYPES)  # the one traversal
    prepared = []
    for n, fmt in enumerate(formats):
        step(f"Checking {LABELS[fmt]}", (0.3 + 0.7 * n / len(formats)) * share)
        prepared.append(_assess(stage, fmt, facts, jev_on))
    return facts, prepared


# Whether the node and the panel ask TypeSafe's Jev about shaders the rules don't know. It leaves the
# machine, so it is off until the artist turns it on. What is sent: shader type names and input names.
ASK_JEV = False


# These writers build the whole file in memory and hold a stop only while they save it. The other two
# write as they go, so once started they finish.
BUILT_FIRST = {"gltf", "x3d"}


def check(stage: Usd.Stage, formats=FORMATS, jev_on: bool = True, on_scene=None) -> list[LossReport]:
    """The LossReport for each format. Writes nothing to the export folder.

    on_scene(inventory) is called with what the scene holds, for a caller that shows it too."""
    formats = _formats(formats)
    with _materialized(stage, text=False) as live:
        facts, prepared = _assess_all(live, formats, jev_on, share=1.0)
        if on_scene is not None:
            on_scene(facts.inventory)
        return [report for report, _writer in prepared]


def preview_url(entry_file: Path) -> str | None:
    """The URL for an export under the repo's stages/ folder, which the server serves.

    An .html file is a page of its own (the glTF export writes one); a USD entry opens in the viewer.
    """
    try:
        rel = Path(entry_file).resolve().relative_to((REPO / "stages").resolve())
    except ValueError:
        return None
    path = f"/stages/{urllib.parse.quote(rel.as_posix(), safe='/')}"
    return f"http://127.0.0.1:{PORT}{path}" if rel.suffix == ".html" else f"http://127.0.0.1:{PORT}/?stage={path}"


def export(stage: Usd.Stage, formats, out_dir, settings: WebSettings | None = None,
           jev_on: bool = True, on_scene=None) -> list[ExportResult]:
    """Write the stage to each format in out_dir. One ExportResult per format, in order.

    An anonymous root layer (a Houdini LOP stage) is flattened and staged to a temporary file
    first; everything is then assessed and written from that file. A format whose report blocks
    writes nothing. An out_dir that overlaps the source folder raises ValueError before anything
    is written: the export never writes into its source.
    """
    formats = _formats(formats)
    out_dir = Path(out_dir)
    with _materialized(stage, text=not {"usd_folder", "usdz"}.isdisjoint(formats)) as live:
        if settings is None:
            settings = read_settings(live)
        # Every report before any writer: a writer's read-only variant round-trip can dirty the
        # source root, and a later report must still describe the stage as it arrived.
        facts, prepared = _assess_all(live, formats, jev_on, share=0.5)
        if on_scene is not None:
            on_scene(facts.inventory)
        will_write = any(not any(i.severity == "blocks" for i in report.items) for report, _ in prepared)
        if will_write and not stage.GetRootLayer().anonymous and stage.GetRootLayer().realPath:
            src = os.path.dirname(os.path.realpath(stage.GetRootLayer().realPath))
            if inside(str(out_dir), _norm(src)) or inside(src, _norm(str(out_dir))):
                raise ValueError(f"The export folder {out_dir} overlaps the source folder {src}. "
                                 "Pick a separate folder: the export never writes into its source.")
        results = []
        for n, (fmt, (report, writer)) in enumerate(zip(formats, prepared)):
            if any(i.severity == "blocks" for i in report.items):  # principle 1: nothing is written
                results.append(ExportResult(fmt, writer.entry_file(live, out_dir), [], 0, report, False))
                continue
            try:
                step(f"Writing {LABELS[fmt]}", 0.5 + 0.5 * n / len(formats))
                with nullcontext() if fmt in BUILT_FIRST else finish_first():
                    result = writer.write(live, facts.inventory, out_dir, settings)
            except Cancelled as stop:
                stop.written = [r.format for r in results if r.files]
                raise
            shown = {"usd_folder": result.entry_file, "gltf": page_file(result.entry_file)}.get(fmt)
            url = preview_url(shown) if result.files and shown else None
            if result.files and fmt == "usd_folder" and url is None:  # say why there is no preview
                result.report = _with_items(result.report, [
                    LossItem("note", "preview_url", 1, [result.entry_file.name], PREVIEW_MISSING, PREVIEW_FIX)])
            result.preview_url = url
            results.append(result)
        return results
