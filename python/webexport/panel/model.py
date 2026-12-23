"""Pure-Python view-model, formatting, and house palette for the Web Export Python Panel.

Copyright (c) 2026 Joseph O. Ibrahim. MIT.

Zero Houdini (`hou`) and zero Qt (`PySide6`) imports here so CI can test the entire
presentation model under plain `usd-core` (blueprint principles 3 and 5).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import re
from typing import Any, Iterable

from ..findings import LOOK, Finding, changed_look, group
from ..report import LossItem, LossReport

# Houdini's own dark greys, so the panel reads as part of the desktop. Colour means one thing each:
# red stops an export, amber changes the look. Nothing else is coloured.
PALETTE: dict[str, str] = {
    "ground": "#262626",
    "field": "#1D1D1D",
    "line": "#3F3E3C",
    "edge": "#6A6761",
    "bright": "#F3F1ED",
    "text": "#D6D3CE",
    "muted": "#A5A29C",
    "faint": "#7D7A75",
    "red": "#F0644A",
    "amber": "#E0B050",
}

FORMAT_META: dict[str, dict[str, str]] = {
    "usd_folder": {"label": "USD Folder", "short": "USD", "ext": ".usda", "subtitle": "The whole stage. Opens in the project's viewer and in any USD app."},
    "gltf": {"label": "glTF", "short": "glTF", "ext": ".glb", "subtitle": "One file and a finished web page. Opens in any browser."},
    "x3d": {"label": "X3D", "short": "X3D", "ext": ".x3d", "subtitle": "The open web standard. Opens in X3D viewers."},
    "usdz": {"label": "USDZ", "short": "USDZ", "ext": ".usdz", "subtitle": "One file for Quick Look on iPhone, iPad and Mac."},
}

# the verdicts as an artist would say them; the keys are the report's own
VERDICT_WORDS: dict[str, str] = {
    "GO": "Nothing changes the look",
    "GO, WITH NOTES": "Will look different from your render",
    "FIX FIRST": "Held back until the red rows are fixed",
}

VERDICT_RANK: dict[str, int] = {
    "IDLE": -1,
    "GO": 0,
    "GO, WITH NOTES": 1,
    "FIX FIRST": 2,
}

@dataclass(frozen=True)
class StageSummary:
    """Compact high-signal facts strip for the currently inspected Solaris stage."""

    up_axis: str = "Y"
    meters_per_unit: float = 1.0
    meshes: int = 0
    instancers: int = 0
    instances: int = 0
    materials: int = 0
    materialx: int = 0
    preview_materials: int = 0
    lights: int = 0
    cameras: int = 0
    variant_sets: int = 0
    textures: int = 0
    volumes: int = 0
    time_range: tuple[float, float] | None = None

    def one_line(self) -> str:
        parts = [
            f"up {self.up_axis}",
            f"{self.meters_per_unit:g} m/unit",
            f"{self.meshes} mesh{'es' if self.meshes != 1 else ''}",
        ]
        if self.instances:
            parts.append(f"{self.instances} instances")
        parts.append(f"{self.materials} mat{'s' if self.materials != 1 else ''}")
        parts.append(f"{self.lights} light{'s' if self.lights != 1 else ''}")
        parts.append(f"{self.cameras} cam{'s' if self.cameras != 1 else ''}")
        if self.variant_sets:
            parts.append(f"{self.variant_sets} variant set{'s' if self.variant_sets != 1 else ''}")
        if self.textures:
            parts.append(f"{self.textures} texture{'s' if self.textures != 1 else ''}")
        if self.volumes:
            parts.append(f"{self.volumes} volume{'s' if self.volumes != 1 else ''}")
        if self.time_range is not None:
            start, end = self.time_range
            parts.append(f"frames {start:g}–{end:g}")
        return "  ·  ".join(parts)


@dataclass
class FormatCardModel:
    """What one format said and wrote: the panel's column header shows it."""

    format: str
    label: str
    ext: str
    subtitle: str
    verdict: str
    blocks: int = 0
    changes: int = 0
    notes: int = 0
    jev_note: str = ""
    items: list[LossItem] = field(default_factory=list)
    exported_files: int = 0
    exported_bytes: int = 0
    validated: bool | None = None
    entry_file: str | None = None
    preview_url: str | None = None

    def export_badge(self) -> str:
        if self.validated is None:
            return "not exported yet"
        if self.exported_files == 0:
            return "not written (blocked)"
        state = "validated" if self.validated else "check failed"
        return f"{self.exported_files} file{'s' if self.exported_files != 1 else ''} · {format_bytes(self.exported_bytes)} · {state}"


@dataclass
class PanelSnapshot:
    """Complete immutable-like snapshot rendered by WebExportPanel."""

    node_path: str = ""
    is_web_export_node: bool = False
    overall_verdict: str = "IDLE"
    stage_summary: StageSummary | None = None
    cards: list[FormatCardModel] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    reports: list[LossReport] = field(default_factory=list)
    headline: str = ""
    error: str = ""
    ask: tuple[str, str] | tuple[()] = ()  # what the artist has to do before anything can run
    preview_url: str | None = None
    updated_at: str = ""


def format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def overall_verdict(reports: Iterable[LossReport]) -> str:
    """Worst verdict across all active formats: FIX FIRST > GO, WITH NOTES > GO > IDLE."""
    reports = list(reports)
    if not reports:
        return "IDLE"
    return max((r.verdict for r in reports), key=lambda v: VERDICT_RANK.get(v, -1))


def build_stage_summary(inv) -> StageSummary | None:
    """Project an Inventory dataclass into a compact StageSummary."""
    if inv is None:
        return None
    return StageSummary(
        up_axis=str(getattr(inv, "up_axis", "Y") or "Y"),
        meters_per_unit=float(getattr(inv, "meters_per_unit", 1.0) or 1.0),
        meshes=len(inv.meshes),
        instancers=len(inv.instancers),
        instances=sum(i.count for i in inv.instancers),
        materials=len(inv.materials),
        materialx=sum(1 for m in inv.materials if m.kind == "materialx"),
        preview_materials=sum(1 for m in inv.materials if m.kind == "preview"),
        lights=len(inv.lights),
        cameras=len(inv.cameras),
        variant_sets=len(inv.variant_sets),
        textures=len(inv.textures),
        volumes=len(inv.volumes),
        time_range=inv.time_range,
    )


def build_format_cards(reports: Iterable[LossReport], results: Iterable[Any] | None = None) -> list[FormatCardModel]:
    """Turn LossReports (and optional ExportResults) into per-format UI cards."""
    by_fmt = {r.format: r for r in (results or ())}
    cards: list[FormatCardModel] = []
    for rep in reports:
        meta = FORMAT_META.get(rep.format, {"label": rep.format, "ext": "", "subtitle": ""})
        res = by_fmt.get(rep.format)
        cards.append(
            FormatCardModel(
                format=rep.format,
                label=meta["label"],
                ext=meta["ext"],
                subtitle=meta["subtitle"],
                verdict=rep.verdict,
                blocks=sum(1 for i in rep.items if i.severity == "blocks"),
                changes=sum(1 for i in rep.items if i.severity == "changes"),
                notes=sum(1 for i in rep.items if i.severity == "note"),
                jev_note=rep.jev_note,
                items=list(rep.items),
                exported_files=len(res.files) if res is not None else 0,
                exported_bytes=int(res.bytes) if res is not None else 0,
                validated=bool(res.validated) if res is not None else None,
                entry_file=str(res.entry_file) if (res is not None and res.entry_file) else None,
                preview_url=res.preview_url if res is not None else None,
            )
        )
    return cards


def build_snapshot(
    node_path: str = "",
    is_web_export_node: bool = False,
    inv=None,
    reports: Iterable[LossReport] = (),
    results: Iterable[Any] | None = None,
    headline: str = "",
    error: str = "",
    ask: tuple[str, str] | tuple[()] = (),
) -> PanelSnapshot:
    """Construct a full PanelSnapshot from core webexport outputs."""
    reports_list = list(reports)
    results_list = list(results) if results is not None else None
    cards = build_format_cards(reports_list, results_list)
    preview = next((c.preview_url for c in cards if c.preview_url), None)
    verdict = "FIX FIRST" if error else overall_verdict(reports_list)
    return PanelSnapshot(
        node_path=node_path,
        is_web_export_node=is_web_export_node,
        overall_verdict=verdict,
        stage_summary=build_stage_summary(inv),
        cards=cards,
        findings=group(reports_list),
        reports=reports_list,
        headline=headline,
        error=error,
        ask=ask,
        preview_url=preview,
        updated_at=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
    )


def format_copy_text(snapshot: PanelSnapshot) -> str:
    """Plain-text report suitable for clipboard copy or the Raw tab."""
    blocks: list[str] = []
    if snapshot.headline:
        blocks.append(snapshot.headline)
    if snapshot.error:
        blocks.append(f"ERROR: {snapshot.error}")
    if snapshot.stage_summary is not None:
        blocks.append(f"STAGE  {snapshot.node_path or '(none)'}\n  {snapshot.stage_summary.one_line()}")
    for rep in snapshot.reports:
        blocks.append(rep.render_text())
    return "\n\n".join(blocks) if blocks else "No report yet. Select a LOP node and click Check."


def format_copy_json(snapshot: PanelSnapshot) -> str:
    """Machine-readable JSON payload for clipboard copy, tickets, or Synapse."""
    payload = {
        "node_path": snapshot.node_path,
        "overall_verdict": snapshot.overall_verdict,
        "headline": snapshot.headline,
        "error": snapshot.error,
        "preview_url": snapshot.preview_url,
        "updated_at": snapshot.updated_at,
        "stage_summary": asdict(snapshot.stage_summary) if snapshot.stage_summary is not None else None,
        "reports": [r.to_json() for r in snapshot.reports],
    }
    return json.dumps(payload, indent=2)


def _count(n: int, noun: str = "thing") -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _names(formats: list[str]) -> str:
    labels = [FORMAT_META.get(f, {}).get("label", f) for f in formats]
    return labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"


def _look(findings: list[Finding]) -> str:
    """What changes the whole picture, as "76 of 82 materials show a stand-in and every light loses its
    linking", or "" when nothing does."""
    said = [f"every {LOOK[topic][0]}" if n == of else f"{n:,} of {of:,} {LOOK[topic][1]}"
            for topic, n, of in changed_look(findings)]
    text = f"{', '.join(said[:-1])} and {said[-1]}" if len(said) > 1 else "".join(said)
    return text[:1].upper() + text[1:]


def answer(findings: list[Finding], reports: Iterable) -> tuple[str, str]:
    """What the checks said, before any export: the panel's headline and the node's own message.

    `reports` is anything with a .format and a .verdict, one for each format that was checked.
    """
    reports = list(reports)
    held = [r.format for r in reports if r.verdict == "FIX FIRST"]
    clear = [r.format for r in reports if r.verdict != "FIX FIRST"]
    blocks = sum(f.severity == "blocks" for f in findings)
    changes = sum(f.severity == "changes" for f in findings)
    look = _look(findings)
    if blocks:
        if clear and look:
            sub = (f"{_names(held)} {'is' if len(held) == 1 else 'are'} held back. "
                   f"{_names(clear)} can be exported, but will not look like your render.")
        elif clear:
            sub = (f"{_names(held)} {'is' if len(held) == 1 else 'are'} held back. "
                   f"{_names(clear)} can be exported.")
        else:
            sub = (f"{_names(held)} is held back." if len(held) == 1 else "Every format is held back.")
        return f"Fix {_count(blocks)} first.", sub
    if look:
        return "Expect a different look.", f"{look}. You can still export."
    if changes:
        sub = f"{_count(changes)} will look different from your render"
        return "Ready to export.", sub + (", depending on the format." if len(reports) > 1 else ".")
    return "Ready to export.", "The checks found nothing that changes the look."


def working_text(action: str, text: str = "Reading the stage") -> tuple[str, str]:
    """What is on screen while it works."""
    hint = "" if "Stopping" in text else " Press Esc to stop."
    return {"Check": "Checking.", "Export": "Exporting."}[action], f"{text}.{hint}"


def stopped_text(action: str, written: list[str], formats: list[str], answered: bool) -> str:
    """What the artist is left with after Esc. `answered`: an earlier check's answer is still shown."""
    left = [f for f in formats if f not in written]
    if written:
        text = f"{action} stopped. {_names(written)} {'was' if len(written) == 1 else 'were'} written"
        return text + (f", {_names(left)} not." if left else ".")
    text = f"{action} stopped." + (" Nothing was written." if action == "Export" else "")
    return text + (" The answer shown is from before." if answered else "")


def headline(snapshot: PanelSnapshot) -> tuple[str, str]:
    """The answer in a few words, and the one sentence that qualifies it."""
    if snapshot.error:
        return "That did not work.", snapshot.error
    if snapshot.ask:
        return snapshot.ask
    if not snapshot.cards:
        return ("Not checked yet.", "Check reads the stage and writes nothing.")

    wrote = [c for c in snapshot.cards if c.exported_files]
    held = [c.format for c in snapshot.cards if c.verdict == "FIX FIRST"]

    if wrote:
        files, size = sum(c.exported_files for c in wrote), format_bytes(sum(c.exported_bytes for c in wrote))
        failed = [c.format for c in wrote if not c.validated]
        sub = f"{_count(files, 'file')}, {size}."
        if failed:
            sub += f" {_names(failed)} did not pass the check on the written file."
        if held:
            blocks = sum(f.severity == "blocks" for f in snapshot.findings)
            sub += f" {_names(held)} {'was' if len(held) == 1 else 'were'} held back: fix {_count(blocks)}."
        elif _look(snapshot.findings):
            sub += f" Expect a different look: {_look(snapshot.findings)[:1].lower()}{_look(snapshot.findings)[1:]}."
        return ("Exported, with a problem." if failed else "Exported."), sub
    return answer(snapshot.findings, snapshot.cards)


def can_export(snapshot: PanelSnapshot) -> bool:
    """False only when a check has said that no format can be written."""
    return not snapshot.cards or any(c.verdict != "FIX FIRST" for c in snapshot.cards)


def short_name(thing: str) -> str:
    """A file by its name, a prim by its path. The full text stays in the tooltip."""
    if thing.startswith("/") and "." not in thing.rsplit("/", 1)[-1]:
        return thing
    return re.split(r"[\\/]", thing)[-1] or thing


def prim_path(thing: str) -> str | None:
    """The prim a finding names, to select it: "/hero:look" and "/mtl/orb (coat)" lose their tails."""
    match = re.match(r"(/\w+(?:/\w+)*)(?=$|:| \()", thing)
    return match[1] if match else None


def sentence(finding: Finding) -> str:
    """What happened and what to do. When formats ask for different fixes, each is named."""
    def tidy(text: str) -> str:
        text = text.strip().rstrip(".")
        return f"{text[:1].upper()}{text[1:]}."

    fixes = finding.fixes
    if not fixes:
        becomes = next((i.becomes for i in finding.formats.values()
                        if i.severity == finding.severity and i.becomes), "")
        return " ".join(tidy(t) for t in (finding.title, becomes) if t)
    # Notes carry fixes too, but a row about a problem gives the fixes for that problem.
    worst = {fmt for fmt, i in finding.formats.items() if i.severity == finding.severity}
    kept = {fix: fmts for fix, fmts in fixes.items() if worst & set(fmts)} or fixes
    if len(kept) == 1:
        return f"{tidy(finding.title)} {tidy(next(iter(kept)))}"
    return f"{tidy(finding.title)} " + " ".join(f"{_names(fmts)}: {fix.rstrip('.')}." for fix, fmts in kept.items())


def build_stylesheet(scale: float = 1.0) -> str:
    """The panel's Qt stylesheet. `scale` is Houdini's UI scale: Qt does not apply it to pixel sizes."""
    p = PALETTE

    def px(n: float) -> str:
        return f"{max(1, round(n * scale))}px"

    return f"""
    QWidget#WebExportPages, QWidget#Body, QScrollArea {{ background: {p['ground']}; border: none; }}
    QWidget#WebExportPages QLabel {{ background: transparent; color: {p['text']}; font-size: {px(13)}; }}
    QWidget#WebExportPages QLabel#Head {{ color: {p['bright']}; font-size: {px(34)}; font-weight: 600; }}
    QWidget#WebExportPages QLabel#Sub {{ font-size: {px(14)}; }}
    QWidget#WebExportPages QLabel#Quiet {{ color: {p['muted']}; font-size: {px(12)}; }}
    QFrame#Rule {{ background: {p['line']}; border: none; max-height: 1px; min-height: 1px; }}
    QPushButton#Thing {{
        background: transparent; border: none; padding: 0; text-align: left;
        color: {p['bright']}; font-size: {px(14)}; font-weight: 600;
    }}
    QPushButton#Thing:hover, QPushButton#Thing:focus {{ text-decoration: underline; }}
    QPushButton#Fold {{
        background: transparent; border: none; padding: {px(8)} 0; text-align: left;
        color: {p['text']}; font-size: {px(13)};
    }}
    QPushButton#Fold:hover, QPushButton#Fold:focus {{ color: {p['bright']}; text-decoration: underline; }}
    QPushButton#Format {{
        background: transparent; border: none; border-bottom: {px(2)} solid transparent;
        padding: {px(3)} 0; color: {p['faint']}; font-size: {px(12)};
    }}
    QPushButton#Format:checked {{ color: {p['bright']}; border-bottom-color: {p['bright']}; }}
    QPushButton#Format:hover, QPushButton#Format:focus {{ color: {p['bright']}; }}
    QPushButton#Action, QToolButton#Action {{
        background: transparent; color: {p['text']}; border: 1px solid {p['edge']};
        border-radius: {px(2)}; padding: {px(7)} {px(14)}; font-size: {px(13)};
    }}
    QPushButton#Action:hover, QToolButton#Action:hover {{ border-color: {p['bright']}; color: {p['bright']}; }}
    QPushButton#Action:focus, QToolButton#Action:focus {{ border-color: {p['bright']}; }}
    QPushButton#Action:disabled {{ color: {p['faint']}; border-color: {p['line']}; }}
    QPushButton#Action:default {{
        background: {p['bright']}; color: {p['field']}; border-color: {p['bright']}; font-weight: 600;
    }}
    QScrollBar:vertical {{ background: {p['ground']}; width: {px(10)}; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {p['edge']}; border-radius: {px(3)}; margin: 0 {px(2)}; min-height: {px(30)}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QToolButton#Action::menu-indicator {{ image: none; }}
    QMenu {{ background: {p['ground']}; color: {p['text']}; border: 1px solid {p['edge']}; padding: {px(5)} 0; font-size: {px(13)}; }}
    QMenu::item {{ padding: {px(6)} {px(40)} {px(6)} {px(18)}; }}
    QMenu::item:selected {{ background: {p['bright']}; color: {p['field']}; }}
    QMenu::separator {{ height: 1px; background: {p['line']}; margin: {px(5)} 0; }}
    QWidget#WebExportPages QLineEdit, QWidget#WebExportPages QDoubleSpinBox {{
        background: {p['field']}; color: {p['text']}; border: 1px solid {p['line']};
        border-radius: {px(2)}; padding: {px(5)} {px(7)}; font-size: {px(13)};
    }}
    QWidget#WebExportPages QLineEdit:focus, QWidget#WebExportPages QDoubleSpinBox:focus {{ border-color: {p['muted']}; }}
    QWidget#WebExportPages QCheckBox {{ background: transparent; color: {p['text']}; font-size: {px(13)}; spacing: {px(7)}; }}
    """
