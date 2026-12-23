"""What a check or an export is doing now, and whether the artist has asked it to stop.

The core calls step() at each stage of the work and tick() once per prim or file. Neither does
anything until someone listens with watched(show). hou_node listens with Houdini's own progress
window; this module knows nothing of Houdini.

    show(text, fraction) -> True when the artist has asked to stop

A stop raises Cancelled at the next step() or tick(). Inside finish_first() it waits: a format is
either written whole or not started.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from time import monotonic

__all__ = ["Cancelled", "finish_first", "step", "tick", "watched"]

INTERVAL = 0.1  # seconds between two calls to show(): often enough for Esc, too rare to slow the work


class Cancelled(Exception):
    """The artist stopped it. `written` names the formats an export had finished by then."""

    def __init__(self, written=()) -> None:
        super().__init__("stopped")
        self.written = list(written)


class _Run:
    def __init__(self, show: Callable[[str, float], bool]) -> None:
        self.show, self.text, self.fraction, self.count = show, "", 0.0, 0
        self.last, self.held, self.stop = 0.0, False, False

    def report(self) -> None:
        self.last = monotonic()
        text = f"{self.text} ({self.count:,})" if self.count else self.text
        if self.stop:
            text += ". Stopping when this format is finished"
        self.stop = bool(self.show(text, self.fraction)) or self.stop
        if self.stop and not self.held:
            raise Cancelled


_run: _Run | None = None


def step(text: str, fraction: float = 0.0) -> None:
    """The next stage of the work, in words, and how far along the whole is (0 to 1)."""
    if _run is not None:
        _run.text, _run.fraction, _run.count = text, fraction, 0
        _run.report()


def tick(n: int = 1) -> None:
    """n more prims or files. tick(0) only listens for a stop, inside the work on one big prim."""
    if _run is not None:
        _run.count += n
        if monotonic() - _run.last > INTERVAL:
            _run.report()


@contextmanager
def finish_first() -> Iterator[None]:
    """Hold a stop until the next step() outside this block."""
    run = _run
    held = run is not None and run.held
    if run is not None:
        run.held = True
    try:
        yield
    finally:
        if run is not None:
            run.held = held


@contextmanager
def watched(show: Callable[[str, float], bool]) -> Iterator[None]:
    global _run
    before, _run = _run, _Run(show)
    try:
        yield
    finally:
        _run = before
