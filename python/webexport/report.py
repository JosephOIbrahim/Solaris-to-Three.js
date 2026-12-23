"""LossReport and LossItem: what will not survive the trip to a format, as data.

Blueprint 4.3. Structure out, never prose: the core returns this, and the terminal,
the panel, the node message and Synapse each render it their own way. render_text()
is the terminal rendering and mirrors tools/web_census.py.
"""
from __future__ import annotations

import json
import textwrap
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Severity = Literal["blocks", "changes", "note"]
Verdict = Literal["FIX FIRST", "GO, WITH NOTES", "GO"]

SEVERITIES: tuple[str, ...] = ("blocks", "changes", "note")
MARKS: dict[str, str] = {"blocks": "x", "changes": "!", "note": "-"}
TITLES: dict[str, str] = {"blocks": "FIX FIRST", "changes": "WILL LOOK DIFFERENT", "note": "WORTH KNOWING"}
LEADS: dict[str, str] = {
    "FIX FIRST": "{n} problem(s) stop this scene loading or looking right.",
    "GO, WITH NOTES": "It will load. Some things will look different from your render.",
    "GO": "Nothing found that stops it. Open it in the viewer.",
}
WIDTH = 72


def _wrapped(text: str) -> list[str]:
    """Indented lines of at most WIDTH. Nothing is cut; a path longer than a line stays whole, to copy."""
    return textwrap.wrap(text, WIDTH, initial_indent=" " * 5, subsequent_indent=" " * 7,
                         break_long_words=False, break_on_hyphens=False)


@dataclass
class LossItem:
    severity: Severity  # x, !, -
    feature: str        # "variant_set", "rect_light", "materialx", ...
    count: int
    examples: list[str] = field(default_factory=list)  # up to 3 prim paths
    becomes: str = ""   # "baked to textures", "dropped", "Switch node", ...
    fix: str | None = None  # what the artist can do, if anything
    of: int | None = None  # how many there are in the scene, where the share decides how much the look changes

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {SEVERITIES}, got {self.severity!r}")


def verdict_for(items: list[LossItem]) -> Verdict:
    """Any blocks gives FIX FIRST; else any changes gives GO, WITH NOTES; else GO."""
    severities = {i.severity for i in items}
    if "blocks" in severities:
        return "FIX FIRST"
    if "changes" in severities:
        return "GO, WITH NOTES"
    return "GO"


@dataclass
class LossReport:
    format: str
    verdict: Verdict
    items: list[LossItem] = field(default_factory=list)
    jev_note: str = ""

    def __post_init__(self) -> None:
        """Refuse a verdict that contradicts the items (blueprint 4.3: the rule is in code)."""
        expected = verdict_for(self.items)
        if self.verdict != expected:
            raise ValueError(f"verdict {self.verdict!r} contradicts the items, which give {expected!r}")

    @classmethod
    def from_items(cls, format: str, items: list[LossItem], jev_note: str = "") -> "LossReport":
        """Build a report with the verdict computed by the rule, never typed by hand."""
        items = list(items)
        return cls(format=format, verdict=verdict_for(items), items=items, jev_note=jev_note)

    def render_text(self) -> str:
        lines = [f"LOSS REPORT   {self.format}", "-" * WIDTH]
        n_blocks = sum(1 for i in self.items if i.severity == "blocks")
        lead = LEADS[self.verdict].format(n=n_blocks)
        lines += [f"{self.verdict:<15}{lead}", ""]
        for sev in SEVERITIES:
            group = [i for i in self.items if i.severity == sev]
            if not group:
                continue
            lines.append(TITLES[sev])
            for it in group:
                lines.append(f"  {MARKS[sev]}  {it.feature:<44}{f'{it.count} of {it.of}' if it.of else it.count:>12}")
                if it.examples:
                    lines += _wrapped(str(it.examples[0]))
                if it.becomes:
                    lines += _wrapped(f"becomes: {it.becomes}")
                if it.fix:
                    lines += _wrapped(f"fix: {it.fix}")
            lines.append("")
        if self.jev_note:
            lines.append(f"  {self.jev_note}")
        lines.append("-" * WIDTH)
        return "\n".join(lines)

    def to_json(self) -> dict[str, Any]:
        """A plain JSON-serialisable dict (json.dumps-ready). from_json() reads it back."""
        return asdict(self)

    def to_json_str(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_json(), indent=indent)

    @classmethod
    def from_json(cls, data: dict[str, Any] | str) -> "LossReport":
        """Inverse of to_json(). Accepts the dict or its json.dumps string.

        The verdict is recomputed from the items, never read from the data: a stale or edited
        verdict in a saved report cannot make it disagree with itself.
        """
        if isinstance(data, str):
            data = json.loads(data)
        items = [
            LossItem(
                severity=i["severity"],
                feature=i["feature"],
                count=int(i["count"]),
                examples=list(i.get("examples", [])),
                becomes=i.get("becomes", ""),
                fix=i.get("fix"),
                of=i.get("of"),
            )
            for i in data.get("items", [])
        ]
        return cls.from_items(data["format"], items, jev_note=data.get("jev_note", ""))
