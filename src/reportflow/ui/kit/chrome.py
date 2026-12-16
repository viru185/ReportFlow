"""App-wide finishing for widgets Qt creates by itself.

The kit's own widgets set themselves up, but some surfaces are made inside Qt — tooltips,
the right-click menu of every text field, the scroll areas inside text editors. One
application event filter catches each of them as it is *polished* (prepared for its first
show) and applies the same treatment as the kit:

- menus and tooltips become frameless and translucent, so their QSS radius shows;
- every scroll area gets smooth wheel scrolling;
- a long one-line tooltip is shown wrapped (0.17) — Qt shows plain text on one line, which
  ran off the screen. The widget's tooltip text itself is never changed.

``install_chrome(app)`` runs once, right after ``apply_theme``.
"""

from __future__ import annotations

import html

from PySide6.QtCore import QEvent, QObject, QRect, Qt
from PySide6.QtGui import QFontMetrics, QHelpEvent
from PySide6.QtGui import Qt as GuiQt
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QMenu,
    QPlainTextEdit,
    QToolTip,
    QWidget,
)

from reportflow.ui.kit.popups import round_popup
from reportflow.ui.kit.views import smooth_scroll

_POLISH = QEvent.Type.Polish
_TOOLTIP = QEvent.Type.ToolTip
# A plain tooltip line longer than this is shown wrapped, about LINE characters a line (left
# to itself Qt narrows a short rich-text tooltip to ~30 characters, tall and thin).
WRAP_AFTER = 90
LINE = 64


def wrapped_tooltip(text: str, char_width: int = 7) -> str | None:
    """``text`` as rich text in a column ``LINE`` characters wide (``char_width`` is the
    tooltip font's average character width), or None when it already fits or is rich."""
    if not text or GuiQt.mightBeRichText(text):
        return None
    if max(len(line) for line in text.splitlines()) <= WRAP_AFTER:
        return None
    body = html.escape(text).replace("\n", "<br>")
    table = f'<table width="{char_width * LINE}" cellspacing="0" cellpadding="0">'
    return f"{table}<tr><td>{body}</td></tr></table>"


class _Chrome(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == _POLISH and isinstance(watched, QWidget):
            _finish(watched)
        elif event.type() == _TOOLTIP and isinstance(watched, QWidget):
            width = QFontMetrics(QToolTip.font()).averageCharWidth()
            wrapped = wrapped_tooltip(watched.toolTip(), width)
            if wrapped is not None and isinstance(event, QHelpEvent):
                QToolTip.showText(
                    event.globalPos(), wrapped, watched, QRect(), watched.toolTipDuration()
                )
                return True
        return False


def _finish(widget: QWidget) -> None:
    if isinstance(widget, QMenu) or widget.inherits("QTipLabel"):
        if not widget.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            round_popup(widget)
    elif isinstance(widget, QAbstractScrollArea) and not isinstance(widget, QPlainTextEdit):
        # QPlainTextEdit scrolls by line, not pixel; Qt's own stepping is right for it.
        smooth_scroll(widget)


def install_chrome(app: QApplication) -> None:
    """Install the finishing filter once per application."""
    if app.property("_rf_chrome"):
        return
    app.setProperty("_rf_chrome", True)
    chrome = _Chrome(app)
    app.installEventFilter(chrome)
