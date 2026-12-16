"""The "Insert placeholder" picker — a popover under the field's button.

Every field that understands placeholders (the email subject, the email body, the output
file name) gets an "Insert placeholder" button. It opens a popover listing exactly the
placeholders that field supports — searchable, grouped, each with what it does and an example
of what it becomes. Double-click a row, press Enter or click Insert to put it at the cursor;
the popover stays open, so placeholders can be added one by one, and closes on Esc or a click
anywhere else (no title bar, no Done button — 0.14). Its list is rebuilt on every open, so
examples such as {job} show the job's current name.

The lists come from the single sources of truth: ``core.email.render.PLACEHOLDERS`` for email
and ``core.output_names.OUTPUT_NAME_TOKENS`` for file names — the Help guide uses them too.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QKeyEvent, QResizeEvent, QShowEvent, QTextCursor
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QPlainTextEdit,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from reportflow.core import placeholders as ph
from reportflow.core.email.render import PLACEHOLDERS, render_subject, sample_context
from reportflow.core.output_names import OUTPUT_NAME_TOKENS, expand_output_name
from reportflow.ui.feedback import InlineNotice
from reportflow.ui.kit import Button, ComboBox, ListWidget, Popover, SegmentButton, segmented

Target = QLineEdit | QPlainTextEdit | QTextEdit
# A field, or a function returning the field to use now (e.g. the current editor tab).
TargetRef = Target | Callable[[], Target]
NB_HYPHEN = "\u2011"
_INLINE_TOKEN = 22  # longer tokens go on their own line


@dataclass(frozen=True)
class Placeholder:
    group: str
    label: str
    token: str
    description: str
    example: str = ""  # what it becomes, e.g. "07-Oct-2026" ("" for whole blocks)
    target: ph.Target = "text"  # where it goes: file names or email text

    @property
    def spec(self) -> ph.Spec | None:
        """Its registry entry when it has formats to pick (dates and times)."""
        match = ph.TOKEN.fullmatch(self.token)
        spec = ph.BY_NAME.get(match.group("name").lower()) if match else None
        return spec if spec is not None and spec.presets else None


def email_placeholders(*, subject: bool = False, now: datetime | None = None) -> list[Placeholder]:
    """Placeholders for the email body — or the subject line (no HTML blocks there)."""
    context = sample_context(now=now)
    result = []
    for group, label, token, description in PLACEHOLDERS:
        if group == "Blocks":
            if subject:
                continue
            example = ""
        else:
            example = render_subject(token, context)
        result.append(Placeholder(group, label, token, description, example))
    return result


def output_name_placeholders(
    *, job_name: str = "", now: datetime | None = None
) -> list[Placeholder]:
    """Tokens for the output file name, with examples for this job."""
    now = now or datetime.now()
    job = job_name.strip() or "Daily report"
    return [
        Placeholder(
            "File name",
            label,
            token,
            description,
            expand_output_name(token, job_name=job, run_id="a1b2c3d4", now=now, workbook="Sales"),
            target="file",
        )
        for label, token, description in OUTPUT_NAME_TOKENS
    ]


# "Which day" choices per offset unit: (offset, label).
_WHEN: dict[str, list[tuple[int, str]]] = {
    "day": [(0, "The run day"), (-1, "1 day before"), (-2, "2 days before"),
            (-7, "7 days before"), (1, "1 day after")],
    "week": [(0, "This week"), (-1, "Last week"), (-2, "2 weeks ago"), (1, "Next week")],
    "month": [(0, "This month"), (-1, "Last month"), (-2, "2 months ago"),
              (-3, "3 months ago"), (1, "Next month")],
    "quarter": [(0, "This quarter"), (-1, "Last quarter"), (1, "Next quarter")],
    "year": [(0, "This year"), (-1, "Last year"), (1, "Next year")],
}  # fmt: skip
_FY_WHEN = [(0, "This financial year"), (-1, "Last financial year"), (1, "Next financial year")]


def _when_choices(spec: ph.Spec) -> list[tuple[int, str]]:
    if not spec.offsets or spec.name == "yesterday":
        return []
    return _FY_WHEN if spec.fiscal else _WHEN.get(spec.unit or "", [])


def _file_safe(fmt: str) -> bool:
    """A format whose text can go into a file name unchanged (no / or :)."""
    sample = ph.format_moment(datetime(2026, 12, 16, 7, 45, 9), fmt)
    return sample == ph.sanitize_file(sample)


class _Builder(QWidget):
    """ "Build your own" — plain choices that make a format, never a code to type. Three short
    rows: order and what goes between; day, month and year side by side; the weekday."""

    def __init__(self, on_change: Callable[[], None]) -> None:
        super().__init__()
        self._on_change = on_change
        self.level = "day"
        self.target: ph.Target = "text"
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(10)
        self.order = ComboBox()
        self.separator = ComboBox()
        self.day = ComboBox()
        self.month = ComboBox()
        self.year = ComboBox()
        self.weekday = ComboBox()
        self.clock = ComboBox()
        self.seconds = QCheckBox("Seconds")

        def labelled(text: str, widget: QWidget) -> QWidget:
            box = QWidget()
            col = QVBoxLayout(box)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(3)
            caption = QLabel(text)
            caption.setProperty("muted", True)
            col.addWidget(caption)
            col.addWidget(widget)
            return box

        self._cells = {
            "order": labelled("Order", self.order),
            "separator": labelled("Between", self.separator),
            "day": labelled("Day", self.day),
            "month": labelled("Month", self.month),
            "year": labelled("Year", self.year),
            "weekday": labelled("Weekday in front", self.weekday),
            "clock": labelled("Clock", self.clock),
        }
        grid.addWidget(self._cells["order"], 0, 0, 1, 2)
        grid.addWidget(self._cells["separator"], 0, 2)
        grid.addWidget(self._cells["day"], 1, 0)
        grid.addWidget(self._cells["month"], 1, 1)
        grid.addWidget(self._cells["year"], 1, 2)
        grid.addWidget(self._cells["weekday"], 2, 0, 1, 3)
        grid.addWidget(self._cells["clock"], 3, 0, 1, 2)
        grid.addWidget(self.seconds, 3, 2, Qt.AlignmentFlag.AlignBottom)
        for column in range(3):
            grid.setColumnStretch(column, 1)
        for box in (self.order, self.separator, self.day, self.month, self.year, self.weekday,
                    self.clock):  # fmt: skip
            box.currentIndexChanged.connect(lambda *_: self._on_change())
        self.seconds.toggled.connect(lambda *_: self._on_change())

    @staticmethod
    def _fill(box: ComboBox, items: list[tuple[str, str]]) -> None:
        box.blockSignals(True)
        box.clear()
        for label, data in items:
            box.addItem(label, data)
        box.blockSignals(False)

    def setup(self, level: str, target: ph.Target) -> None:
        self.level, self.target = level, target
        seps = [("dot  .", "."), ("dash  -", "-"), ("slash  /", "/"), ("underscore  _", "_"),
                ("space", " "), ("nothing", "")]  # fmt: skip
        if level == "time":
            seps = [("colon  :", ":"), ("dot  .", "."), ("dash  -", "-"), ("nothing", "")]
        if target == "file":
            seps = [s for s in seps if s[1] not in ("/", ":")]
        self._fill(self.separator, seps)
        self._fill(self.day, [("16", "dd"), ("6", "d")])
        self._fill(self.month, [("12", "mm"), ("1", "m"), ("Dec", "mmm"), ("December", "mmmm")])
        self._fill(self.year, [("2026", "yyyy"), ("26", "yy")])
        self._fill(self.weekday, [("none", ""), ("Wed", "ddd "), ("Wednesday", "dddd, ")])
        self._fill(self.clock, [("24-hour  (16:45)", "24"), ("12-hour  (4:45 PM)", "12")])
        if level == "day":
            self._fill(
                self.order,
                [("day month year", "dmy"), ("year month day", "ymd"), ("month day year", "mdy")],
            )
        elif level == "month":
            self._fill(self.order, [("month year", "my"), ("year month", "ym")])
        shown = {
            "day": {"order", "separator", "day", "month", "year", "weekday"},
            "month": {"order", "separator", "month", "year"},
            "time": {"separator", "clock"},
        }[level]
        for key, cell in self._cells.items():
            cell.setVisible(key in shown)
        self.seconds.setVisible(level == "time")

    def format(self) -> str:
        sep = self.separator.currentData() or ""
        if self.level == "time":
            twelve = self.clock.currentData() == "12"
            parts = ["h" if twelve else "hh", "mm"]
            if self.seconds.isChecked():
                parts.append("ss")
            return sep.join(parts) + (" AM/PM" if twelve else "")
        pieces = {
            "d": self.day.currentData(),
            "m": self.month.currentData(),
            "y": self.year.currentData(),
        }
        order = self.order.currentData() or ("dmy" if self.level == "day" else "my")
        text = sep.join(pieces[key] for key in order)
        if self.level == "day":
            text = (self.weekday.currentData() or "") + text
        return text


class _FormatPage(QWidget):
    """Step two for a date or time: which day, then a ready format (each shown as a live
    example) or "Build your own"; the line above Insert shows exactly what goes in."""

    def __init__(self, on_back: Callable[[], None], on_done: Callable[[str], None]) -> None:
        super().__init__()
        self._on_done = on_done
        self.spec: ph.Spec | None = None
        self.target: ph.Target = "text"
        self._presets: list[str] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        back = Button("‹  All placeholders", small=True, variant="quiet")
        back.setObjectName("placeholderBack")
        back.clicked.connect(on_back)
        head.addWidget(back)
        head.addStretch(1)
        lay.addLayout(head)
        self.title = QLabel("")
        self.title.setObjectName("placeholderName")
        lay.addWidget(self.title)
        when_row = QHBoxLayout()
        when_row.setSpacing(8)
        self.when_label = QLabel("Which")
        self.when = ComboBox()
        self.when.currentIndexChanged.connect(lambda *_: self._refresh_examples())
        when_row.addWidget(self.when_label)
        when_row.addWidget(self.when, 1)
        lay.addLayout(when_row)
        self.ready_mode = SegmentButton("Ready formats")
        self.build_mode = SegmentButton("Build your own")
        modes = QButtonGroup(self)
        modes.setExclusive(True)
        for button in (self.ready_mode, self.build_mode):
            modes.addButton(button)
        self.ready_mode.setChecked(True)
        segmented([self.ready_mode, self.build_mode])
        self.ready_mode.toggled.connect(lambda *_: self._show_mode())
        self.mode_row = QWidget()
        mode_lay = QHBoxLayout(self.mode_row)
        mode_lay.setContentsMargins(0, 0, 0, 0)
        mode_lay.setSpacing(0)
        mode_lay.addWidget(self.ready_mode)
        mode_lay.addWidget(self.build_mode)
        mode_lay.addStretch(1)
        lay.addWidget(self.mode_row)
        self.formats = ListWidget()
        self.formats.setObjectName("placeholderFormats")
        self.formats.currentRowChanged.connect(lambda *_: self._update())
        self.formats.itemDoubleClicked.connect(lambda *_: self._done())
        self.builder = _Builder(self._update)
        builder_page = QWidget()
        builder_lay = QVBoxLayout(builder_page)
        builder_lay.setContentsMargins(0, 4, 0, 0)
        builder_lay.addWidget(self.builder)
        builder_lay.addStretch(1)
        self.choice = QStackedWidget()
        self.choice.addWidget(self.formats)
        self.choice.addWidget(builder_page)
        lay.addWidget(self.choice, 1)
        self.preview = QLabel("")
        self.preview.setObjectName("placeholderAbout")
        self.preview.setWordWrap(True)
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        bottom.addWidget(self.preview, 1)
        self.done_button = Button("Insert", variant="primary")
        self.done_button.clicked.connect(self._done)
        bottom.addWidget(self.done_button, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(bottom)

    def show_for(
        self,
        spec: ph.Spec,
        target: ph.Target,
        *,
        offset: int = 0,
        fmt: str | None = None,
        replacing: bool = False,
    ) -> None:
        self.spec, self.target = spec, target
        self.title.setText(f"{spec.label} — pick a format")
        self.done_button.setText("Replace" if replacing else "Insert")
        choices = _when_choices(spec)
        self.when.blockSignals(True)
        self.when.clear()
        for value, label in choices:
            self.when.addItem(label, value)
        if offset and offset not in [v for v, _ in choices]:
            self.when.addItem(f"{offset:+d}", offset)
        self.when.setCurrentIndex(max(self.when.findData(offset), 0))
        self.when.blockSignals(False)
        self.when.setVisible(bool(choices))
        self.when_label.setVisible(bool(choices))
        presets = [f for f in spec.presets if target != "file" or _file_safe(f)]
        default = spec.file_format if target == "file" else spec.text_format
        if default and default not in presets:
            presets.insert(0, default)
        if fmt and fmt not in presets:
            presets.insert(0, fmt)
        self._presets = presets
        self.mode_row.setVisible(bool(spec.level))
        if spec.level:
            self.builder.setup(spec.level, target)
        self.ready_mode.setChecked(True)
        self._refresh_examples(select=fmt or default)
        self._show_mode()

    def _show_mode(self) -> None:
        building = self.build_mode.isChecked() and bool(self.spec and self.spec.level)
        self.choice.setCurrentIndex(1 if building else 0)
        self._update()

    def _refresh_examples(self, select: str | None = None) -> None:
        if self.spec is None:
            return
        keep = select if select is not None else self._selected_preset()
        self.formats.blockSignals(True)
        self.formats.clear()
        values = ph.sample_values()
        for fmt in self._presets:
            text = ph.render_one(self.spec, values, self.target, self._offset(), fmt) or fmt
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, fmt)
            item.setToolTip(f"Format code: {fmt}")
            self.formats.addItem(item)
        row = next(
            (
                i
                for i in range(self.formats.count())
                if self.formats.item(i).data(Qt.ItemDataRole.UserRole) == keep
            ),
            0,
        )
        self.formats.setCurrentRow(row)
        self.formats.blockSignals(False)
        self._update()

    def _offset(self) -> int:
        data = self.when.currentData()
        return int(data) if not self.when.isHidden() and data is not None else 0

    def _selected_preset(self) -> str | None:
        item = self.formats.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def chosen_format(self) -> str:
        if self.choice.currentIndex() == 1:
            return self.builder.format()
        return self._selected_preset() or ""

    def token(self) -> str:
        assert self.spec is not None
        fmt = self.chosen_format()
        default = self.spec.file_format if self.target == "file" else self.spec.text_format
        return ph.token(self.spec.name, self._offset(), None if fmt == default else fmt)

    def _update(self) -> None:
        if self.spec is None:
            return
        token = self.token()
        example = ph.example(token, self.target)
        self.preview.setText(f"{token}  →  {example.replace('-', NB_HYPHEN)}")

    def _done(self) -> None:
        if self.spec is not None:
            self._on_done(self.token())


def _resolve(target: TargetRef) -> Target:
    return target if isinstance(target, QLineEdit | QPlainTextEdit | QTextEdit) else target()


def insert_at_cursor(target: Target, text: str) -> None:
    if isinstance(target, QLineEdit):
        target.insert(text)
    else:
        target.insertPlainText(text)


def _text_and_cursor(target: Target) -> tuple[str, int]:
    if isinstance(target, QLineEdit):
        return target.text(), target.cursorPosition()
    return target.toPlainText(), target.textCursor().position()


def replace_span(target: Target, start: int, end: int, text: str) -> None:
    """Put ``text`` in place of characters ``start``..``end`` (undo-able, like typing)."""
    if isinstance(target, QLineEdit):
        target.setSelection(start, end - start)
        target.insert(text)
        return
    cursor = target.textCursor()
    cursor.setPosition(start)
    cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
    cursor.insertText(text)
    target.setTextCursor(cursor)


class _Row(QFrame):
    """One placeholder: name and token on top, what it does and an example below, Insert."""

    def __init__(
        self,
        item: Placeholder,
        on_insert: Callable[[Placeholder], None],
        on_format: Callable[[Placeholder], None] | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("placeholderRow")
        self.item = item
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 8, 6)
        row.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(2)
        name = QLabel(item.label)
        name.setObjectName("placeholderName")
        name.setTextFormat(Qt.TextFormat.PlainText)
        token = QLabel(item.token)
        token.setObjectName("placeholderToken")
        # Plain text: a block such as <ul>…</ul> must show as written, not as a list.
        token.setTextFormat(Qt.TextFormat.PlainText)
        token.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        if len(item.token) > _INLINE_TOKEN:
            # A long token gets its own line instead of being cut off.
            token.setWordWrap(True)  # whole blocks are long: show all of it, wrapped
            text.addWidget(name)
            text.addWidget(token)
        else:
            top = QHBoxLayout()
            top.setSpacing(8)
            top.addWidget(name)
            top.addWidget(token)
            top.addStretch(1)
            text.addLayout(top)
        detail = item.description
        if item.example:
            # Non-breaking hyphens: an example like 20-Nov-2026 never splits across lines.
            detail += f"  →  {item.example.replace('-', NB_HYPHEN)}"
        about = QLabel(detail)
        about.setObjectName("placeholderAbout")
        about.setTextFormat(Qt.TextFormat.PlainText)
        about.setWordWrap(True)
        text.addWidget(about)
        row.addLayout(text, 1)
        self.insert_button = Button(
            "Insert", small=True, tooltip=f"Insert {item.token} at the cursor"
        )
        self.insert_button.setObjectName("placeholderInsert")
        self.insert_button.clicked.connect(lambda: on_insert(item))
        buttons = QVBoxLayout()
        buttons.setSpacing(4)
        buttons.addWidget(self.insert_button)
        self.format_button: Button | None = None
        if on_format is not None and item.spec is not None:
            # Dates and times: pick the day and the format from examples — no codes to type.
            self.format_button = Button(
                "Format…", small=True, variant="quiet", tooltip="Pick the day and the format"
            )
            self.format_button.setObjectName("placeholderFormat")
            self.format_button.clicked.connect(lambda: on_format(item))
            buttons.addWidget(self.format_button)
        row.addLayout(buttons)


class PlaceholderPicker(Popover):
    """A popover that inserts placeholders into ``target`` at its cursor."""

    WIDTH, HEIGHT = 460, 470

    def __init__(
        self,
        target: TargetRef,
        items: list[Placeholder],
        *,
        field_name: str,
        parent: QWidget | None = None,
        read_only_message: str = "This field can't be edited right now.",
    ) -> None:
        super().__init__(parent or _resolve(target).window(), name="placeholderPicker")
        self._read_only_message = read_only_message
        self.setAccessibleName(f"Insert placeholder — {field_name}")
        self._target = target
        self._field_name = field_name
        self.setFixedSize(self.WIDTH, self.HEIGHT)

        layout = self.body
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)
        title = QLabel(f"Insert into {field_name.lower()}")
        title.setProperty("popoverTitle", True)
        layout.addWidget(title)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search placeholders…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        layout.addWidget(self.search)

        # Rows follow the list's width (descriptions wrap) — never a sideways scroll.
        self.list = ListWidget()
        self.list.setObjectName("placeholderList")
        self.list.setSpacing(0)
        self.list.setResizeMode(ListWidget.ResizeMode.Adjust)
        self.list.itemDoubleClicked.connect(self._insert_item)
        self.list.itemActivated.connect(self._insert_item)

        # Page 1: the list; page 2: a date/time's day and format (0.17).
        list_page = QWidget()
        list_lay = QVBoxLayout(list_page)
        list_lay.setContentsMargins(0, 0, 0, 0)
        list_lay.setSpacing(8)
        layout.removeWidget(self.search)  # moves onto the list page
        list_lay.addWidget(self.search)
        list_lay.addWidget(self.list, 1)
        self.format_page = _FormatPage(self.show_list, self._insert_token)
        self.pages = QStackedWidget()
        self.pages.addWidget(list_page)
        self.pages.addWidget(self.format_page)
        layout.addWidget(self.pages, 1)
        self._replace: tuple[int, int] | None = None  # the token "Change format" replaces

        self.notice = InlineNotice()
        layout.addWidget(self.notice)

        self._rows: list[tuple[QListWidgetItem, _Row]] = []
        self._headers: dict[str, QListWidgetItem] = {}
        self._fill(items)

    # -- content --

    def set_items(self, items: list[Placeholder]) -> None:
        """Rebuild the list (on every open, so examples follow the field's job)."""
        self.list.clear()
        self._rows = []
        self._headers = {}
        self._fill(items)
        self._filter(self.search.text())

    def _fill(self, items: list[Placeholder]) -> None:
        for group in dict.fromkeys(i.group for i in items):
            header = QListWidgetItem()  # the label below draws the name, once
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setData(Qt.ItemDataRole.UserRole, None)
            self.list.addItem(header)
            label = QLabel(group.upper())
            label.setObjectName("placeholderGroup")
            self.list.setItemWidget(header, label)
            header.setSizeHint(label.sizeHint())
            self._headers[group] = header
            for item in (i for i in items if i.group == group):
                entry = QListWidgetItem()
                entry.setData(Qt.ItemDataRole.UserRole, item)
                self.list.addItem(entry)
                row = _Row(item, self.insert, self.show_format)
                self.list.setItemWidget(entry, row)
                self._rows.append((entry, row))
        self._fit_rows()
        self._select_first_visible()

    def _fit_rows(self) -> None:
        """Size every row to the list's current width, wrapping its description."""
        viewport = self.list.viewport()
        width = max(200, (viewport.width() if viewport is not None else 400) - 4)
        for entry, row in self._rows:
            row.setFixedWidth(width)
            layout = row.layout()
            height = layout.totalHeightForWidth(width) if layout is not None else -1
            entry.setSizeHint(QSize(width, height if height > 0 else row.sizeHint().height()))

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_rows()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._fit_rows()

    def items(self) -> list[Placeholder]:
        return [row.item for _, row in self._rows]

    def visible_tokens(self) -> list[str]:
        return [row.item.token for entry, row in self._rows if not entry.isHidden()]

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        shown_groups: set[str] = set()
        for entry, row in self._rows:
            item = row.item
            hay = f"{item.label} {item.token} {item.description} {item.example}".casefold()
            visible = needle in hay
            entry.setHidden(not visible)
            if visible:
                shown_groups.add(item.group)
        for group, header in self._headers.items():
            header.setHidden(group not in shown_groups)
        self._select_first_visible()

    def _select_first_visible(self) -> None:
        for entry, _row in self._rows:
            if not entry.isHidden():
                self.list.setCurrentItem(entry)
                return

    # -- inserting --

    def _insert_item(self, entry: QListWidgetItem) -> None:
        item = entry.data(Qt.ItemDataRole.UserRole)
        if isinstance(item, Placeholder):
            self.insert(item)

    def insert(self, item: Placeholder) -> None:
        self._insert_token(item.token)

    def _insert_token(self, token: str) -> None:
        target = _resolve(self._target)
        if target.isReadOnly():
            self.notice.show_notice(self._read_only_message, "warning")
            return
        if self._replace is not None:
            replace_span(target, *self._replace, token)
            self._replace = None
            self.notice.show_notice(f"Changed to {token} in {self._field_name}.", "success")
        else:
            insert_at_cursor(target, token)
            self.notice.show_notice(f"Inserted {token} into {self._field_name}.", "success")
        self.show_list()

    # -- the format page --

    def show_format(
        self,
        item: Placeholder,
        *,
        offset: int = 0,
        fmt: str | None = None,
        replace: tuple[int, int] | None = None,
    ) -> None:
        """Step two for a date/time: pick the day and the format (``replace``: the span of
        the placeholder under the cursor, for "Change format")."""
        spec = item.spec
        if spec is None:
            return
        self._replace = replace
        self.format_page.show_for(
            spec, item.target, offset=offset, fmt=fmt, replacing=replace is not None
        )
        self.pages.setCurrentWidget(self.format_page)
        self.format_page.formats.setFocus()

    def show_list(self) -> None:
        self.pages.setCurrentIndex(0)
        self.search.setFocus()

    def eventFilter(self, watched: object, event: object) -> bool:  # noqa: N802
        # Up/Down/Enter in the search box drive the list, so the keyboard alone is enough.
        if watched is self.search and isinstance(event, QKeyEvent):
            if event.type() == QKeyEvent.Type.KeyPress:
                key = event.key()
                if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                    self._step(1 if key == Qt.Key.Key_Down else -1)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    current = self.list.currentItem()
                    if current is not None and not current.isHidden():
                        self._insert_item(current)
                    return True
        return super().eventFilter(watched, event)  # type: ignore[arg-type]

    def _step(self, delta: int) -> None:
        visible = [entry for entry, _ in self._rows if not entry.isHidden()]
        if not visible:
            return
        current = self.list.currentItem()
        index = visible.index(current) if current in visible else -1
        target = visible[max(0, min(len(visible) - 1, index + delta))]
        self.list.setCurrentItem(target)
        self.list.scrollToItem(target)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            current = self.list.currentItem()
            if current is not None:
                self._insert_item(current)
            event.accept()
            return
        super().keyPressEvent(event)


class PlaceholderButton(Button):
    """ "{ } Insert placeholder" next to a field; opens (or re-shows) its picker."""

    def __init__(
        self,
        target: TargetRef,
        items: Callable[[], list[Placeholder]],
        *,
        field_name: str,
        parent: QWidget | None = None,
        read_only_message: str = "This field can't be edited right now.",
    ) -> None:
        super().__init__(
            "{ }  Insert placeholder",
            parent,
            tooltip=f"Pick a placeholder to insert into the {field_name.lower()}",
        )
        self.setObjectName("placeholderButton")
        self._target = target
        self._items = items
        self._field_name = field_name
        self._read_only_message = read_only_message
        self.picker: PlaceholderPicker | None = None
        self.clicked.connect(self.open_picker)

    def open_picker(self) -> PlaceholderPicker:
        if self.picker is None:
            self.picker = PlaceholderPicker(
                self._target,
                self._items(),
                field_name=self._field_name,
                parent=self.window(),
                read_only_message=self._read_only_message,
            )
        else:
            self.picker.set_items(self._items())  # examples follow the job as it is now
        self.picker.search.clear()
        self.picker.notice.clear_notice()
        # Closing puts the keyboard back in the field, ready to keep typing.
        target = _resolve(self._target)
        self.picker.set_return_focus(target)
        self.picker.show_list()
        self.picker.open_at(self, focus=self.picker.search, align="right")
        # The cursor is on a date/time placeholder: open straight at "change its format".
        text, position = _text_and_cursor(target)
        match = ph.token_at(text, position)
        if match is not None:
            item = next(
                (
                    i
                    for i in self.picker.items()
                    if i.spec is not None and i.spec.name == match.group("name").lower()
                ),
                None,
            )
            if item is not None:
                self.picker.show_format(
                    item,
                    offset=int(match.group("offset") or 0),
                    fmt=match.group("fmt"),
                    replace=(match.start(), match.end()),
                )
        return self.picker
