"""The three.js page that goes out with a .glb, so the export folder can be hosted as it is.

viewer/page holds the page, solaris-three.js and the parts of three.js it imports, all MIT. They are
copied, never linked: the folder needs no install, no CDN and no Needle package.
"""
from __future__ import annotations

import html
import json
import re
import shutil
from pathlib import Path
from urllib.parse import quote

SOURCE = Path(__file__).resolve().parents[3] / "viewer" / "page"
LIBRARY = "solaris-three"  # the folder beside the page


def page_file(entry: Path) -> Path:
    return entry.with_suffix(".html")


def page_title(title: str | None) -> str:
    """The title as a visitor reads it: the stage's file name stands in for one, without its .usda."""
    return re.sub(r"\.usd[acz]?$", "", title or "", flags=re.IGNORECASE)


def write_page(entry: Path, title: str) -> list[Path]:
    """Write <name>.html and its library folder beside <name>.glb. Returns every file written."""
    model = json.dumps("./" + quote(entry.name))
    body = (SOURCE / "page.html").read_text(encoding="utf-8")
    body = body.replace("{{model}}", model).replace("{{title}}", html.escape(title))
    page = page_file(entry)
    page.write_text(body, encoding="utf-8")
    files = [page]
    for source in sorted([SOURCE / "solaris-three.js", *(SOURCE / "three").rglob("*")]):
        if source.is_file():
            target = entry.parent / LIBRARY / source.relative_to(SOURCE)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            files.append(target)
    return files
