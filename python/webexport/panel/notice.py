"""What the artist sees between a click and the end of a long call into USD.

Houdini draws nothing while Python runs, and its own progress window did not appear in 22.0.508. So the
words have to reach the screen before the work starts, and nothing here runs a nested event loop to get
them there: Houdini could cook, or close the scene, in the middle of our work.
"""
from __future__ import annotations

from collections.abc import Callable

try:
    from PySide6 import QtCore, QtWidgets
except ImportError:  # pragma: no cover - fallback for older Qt5 hosts
    from PySide2 import QtCore, QtWidgets  # type: ignore

from .model import working_text

SETTLE = 100  # milliseconds from a window's first paint to the work, so the paint has reached the screen
GIVE_UP = 1500  # milliseconds after which the work starts even if the window never painted


def on_screen(widget) -> bool:
    """True when repaint() on it reaches the screen at once. A window that just opened is not there yet."""
    handle = widget.window().windowHandle()
    return widget.isVisible() and handle is not None and handle.isExposed()


def paint_now(widget) -> None:
    """Draw it without returning to Houdini's event loop, with its new text laid out."""
    if widget.layout() is not None:
        widget.layout().activate()
    widget.repaint()


class _AfterPaint(QtCore.QObject):
    """Calls work once the widget has painted. It belongs to the widget, and goes with it."""

    def __init__(self, widget, work: Callable[[], None]) -> None:
        super().__init__(widget)
        self._work = work
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._go)
        self._timer.start(GIVE_UP)
        widget.installEventFilter(self)

    def eventFilter(self, widget, event) -> bool:
        if event.type() == QtCore.QEvent.Type.Paint:
            widget.removeEventFilter(self)
            self._timer.start(SETTLE)
        return False

    def _go(self) -> None:
        self.parent().removeEventFilter(self)
        self.deleteLater()
        self._work()


def when_painted(widget, work: Callable[[], None]) -> None:
    """Run work now if the widget is on screen, else as soon as it has painted."""
    if on_screen(widget):
        paint_now(widget)
        work()
    else:
        _AfterPaint(widget, work)


class Notice(QtWidgets.QFrame):
    """A small window that says what a button on the node is doing. It takes no focus.

    Get it from notice(). There is one, hidden between uses and never deleted: deleting it from the
    timer that ran the work crashed Python.
    """

    def __init__(self, parent=None) -> None:
        flags = QtCore.Qt.WindowType
        super().__init__(parent, flags.Tool | flags.FramelessWindowHint | flags.WindowDoesNotAcceptFocus)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self._action = "Check"
        self.label = QtWidgets.QLabel()
        self.label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        column = QtWidgets.QVBoxLayout(self)
        column.setContentsMargins(24, 18, 24, 18)
        column.addWidget(self.label)

    def begin(self, action: str) -> None:
        self._action = action
        self.label.setText(" ".join(working_text(action)))
        self.resize(max(460, self.sizeHint().width()), self.sizeHint().height())
        if self.parentWidget() is not None:
            self.move(self.parentWidget().frameGeometry().center() - self.rect().center())
        self.show()

    def say(self, text: str, _fraction: float = 0.0) -> None:
        self.label.setText(" ".join(working_text(self._action, text)))
        paint_now(self)


_notice: Notice | None = None


def notice(action: str, parent=None) -> Notice:
    """The one notice, on screen as soon as Houdini's event loop runs again."""
    global _notice
    if _notice is None:
        _notice = Notice(parent)
    _notice.begin(action)
    return _notice
