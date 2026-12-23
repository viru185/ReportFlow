"""Visual schedule builder: a list of rules — Daily / Weekly / Monthly / Custom (cron).

A job can combine rules, e.g. "daily at 06:00" plus "every Sunday at 10:00". Each rule is a
compact card: its kind, a row of run times (each a small pill with its own ×), and for weekly
rules a Mon…Sun toggle. "+ Add time" opens a small picker that adds the time and closes, so a
time on screen is always a time that will run (the old always-visible picker left people
unsure whether the time in the box was added). No rules = manual only. Compiles to cron
expressions via the pure ``schedule_compile`` helpers. Rules are listed in the order the user
arranges them: drag a rule's grip (⠿, beside its kind) or press Alt+↑ / Alt+↓ (0.15).
"""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import QEvent, QObject, Qt, QTime, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from reportflow.core import cron as cron_rules
from reportflow.ui.feedback import flash, repolish
from reportflow.ui.kit import (
    Button,
    ComboBox,
    IconButton,
    Popover,
    Reorder,
    SegmentButton,
    TimeEdit,
    segmented,
)
from reportflow.ui.schedule_compile import (
    WEEKDAYS,
    ScheduleRule,
    compile_rules,
    describe,
    find_conflicts,
    parse_crons,
    problem_lines,
)
from reportflow.ui.widgets import FlowLayout

_KINDS = [
    ("Daily", "daily"),
    ("Weekly", "weekly"),
    ("Monthly", "monthly"),
    ("Custom (cron)", "cron"),
]
_LABEL_WIDTH = 64  # "Runs at" / "On" line up


def _parse_month_days(text: str) -> list[int]:
    days: list[int] = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit() or not 1 <= int(part) <= 31:
            raise ValueError(f"day of the month must be 1-31, got {part!r}")
        days.append(int(part))
    return days


def _row_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("muted", True)
    label.setFixedWidth(_LABEL_WIDTH)
    label.setMinimumHeight(26)  # centred on the first line of pills / toggles
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return label


class _TimePill(QFrame):
    """One run time; only its × removes it."""

    remove_requested = Signal(str)

    def __init__(self, time: str) -> None:
        super().__init__()
        self.time = time
        self.setProperty("timePill", True)
        self.setFixedHeight(26)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 0, 3, 0)
        row.setSpacing(2)
        label = QLabel(time)
        label.setObjectName("timePillText")
        row.addWidget(label)
        remove = IconButton("×", f"Remove {time}", variant="close", size=20, focusable=False)
        remove.setObjectName("timePillRemove")
        remove.setAccessibleName(f"Remove run time {time}")
        remove.clicked.connect(lambda: self.remove_requested.emit(self.time))
        row.addWidget(remove)
        self.remove_button = remove


class _TimePopover(Popover):
    """The small picker "+ Add time" opens: choose a time, Add (or Enter), and it closes."""

    def __init__(self, row: _RuleRow) -> None:
        super().__init__(row, name="timePopover")
        self._row = row
        title = QLabel("Add a run time")
        title.setObjectName("timePopoverTitle")
        self.body.addWidget(title)
        line = QHBoxLayout()
        line.setSpacing(8)
        self.time_edit = TimeEdit()
        self.time_edit.setFixedWidth(110)
        self.time_edit.timeChanged.connect(self._check)
        self.time_edit.installEventFilter(self)
        self.add_button = Button("Add", variant="primary")
        self.add_button.clicked.connect(self.submit)
        line.addWidget(self.time_edit)
        line.addWidget(self.add_button)
        self.body.addLayout(line)
        self.error = QLabel("")
        self.error.setObjectName("fieldError")
        self.error.hide()
        self.body.addWidget(self.error)

    def open_for(self, anchor: QWidget, time: QTime) -> None:
        self.time_edit.setTime(time)
        self._check()
        self.open_at(anchor, focus=self.time_edit)
        self.time_edit.selectAll()

    def _text(self) -> str:
        return self.time_edit.time().toString("HH:mm")

    def _check(self) -> None:
        duplicate = self._text() in self._row.times()
        self.add_button.setEnabled(not duplicate)
        self.error.setText(f"{self._text()} is already in this schedule." if duplicate else "")
        self.error.setVisible(duplicate)
        self.adjustSize()

    def submit(self) -> None:
        if self._row.add_time(self._text()):
            self.hide()
        else:
            self._check()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            watched is self.time_edit
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self.submit()
            return True
        return super().eventFilter(watched, event)


class _RuleRow(QFrame):
    """One schedule rule. Emits ``changed`` on any edit; ``remove_requested`` on Remove."""

    changed = Signal()
    remove_requested = Signal(object)

    def __init__(self, rule: ScheduleRule, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", True)  # the app QSS styles card frames
        self._times: list[str] = sorted(rule.times)
        self._pills: dict[str, _TimePill] = {}
        self.popover: _TimePopover | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 12, 12)  # the left margin holds the drag grip
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.kind = ComboBox(min_chars=8)
        for label, key in _KINDS:
            self.kind.addItem(label, key)
        self.kind.setCurrentIndex(max(self.kind.findData(rule.kind), 0))
        self.kind.setFixedWidth(170)
        self.kind.currentIndexChanged.connect(self._on_kind_changed)
        delete = Button("Remove", variant="quiet-danger", tooltip="Remove this schedule")
        delete.setObjectName("removeSchedule")
        delete.clicked.connect(lambda *_: self.remove_requested.emit(self))
        top.addWidget(self.kind)
        top.addStretch()
        top.addWidget(delete)
        lay.addLayout(top)

        # Weekly: one row of day toggles (three letters, so T/S are never ambiguous).
        self.weekday_row = QWidget()
        wd_lay = QHBoxLayout(self.weekday_row)
        wd_lay.setContentsMargins(0, 0, 0, 0)
        wd_lay.setSpacing(0)
        wd_lay.addWidget(_row_label("On"))
        self.weekday_checks: dict[str, SegmentButton] = {}
        for day in WEEKDAYS:
            toggle = SegmentButton(day.capitalize())
            toggle.setChecked(day in rule.weekdays)
            toggle.setFixedWidth(52)
            toggle.toggled.connect(lambda *_: self.changed.emit())
            self.weekday_checks[day] = toggle
            wd_lay.addWidget(toggle)
        segmented(list(self.weekday_checks.values()))
        wd_lay.addStretch()
        lay.addWidget(self.weekday_row)

        self.month_days = QLineEdit(", ".join(str(d) for d in rule.month_days))
        self.month_days.setPlaceholderText("e.g. 1, 15")
        self.month_days.setToolTip(
            "Comma-separated days, e.g. 1, 15. Days absent from a month are skipped."
        )
        self.month_days.setMaximumWidth(260)
        self.month_days.textChanged.connect(self.changed)
        self.month_row = QWidget()
        month_lay = QHBoxLayout(self.month_row)
        month_lay.setContentsMargins(0, 0, 0, 0)
        month_lay.setSpacing(8)
        month_lay.addWidget(_row_label("On days"))
        month_lay.addWidget(self.month_days)
        month_lay.addStretch()
        lay.addWidget(self.month_row)

        # Run times: pills, then "+ Add time" at the end of the same row.
        self.times_row = QWidget()
        times_lay = QHBoxLayout(self.times_row)
        times_lay.setContentsMargins(0, 0, 0, 0)
        times_lay.setSpacing(0)
        runs_at = _row_label("Runs at")
        times_lay.addWidget(runs_at, 0, Qt.AlignmentFlag.AlignTop)
        self._pill_box = QWidget()
        self._flow = FlowLayout(self._pill_box, spacing=6)
        self._flow.setContentsMargins(0, 0, 0, 0)
        self.no_times = QLabel("No run times yet")
        self.no_times.setProperty("muted", True)
        self.add_time_button = Button(
            "+ Add time", variant="dashed", pill=True, tooltip="Add a time this schedule runs at"
        )
        self.add_time_button.setObjectName("addTime")
        self.add_time_button.clicked.connect(self.open_time_picker)
        self._flow.addWidget(self.no_times)
        self._flow.addWidget(self.add_time_button)
        times_lay.addWidget(self._pill_box, 1)
        lay.addWidget(self.times_row)

        self.cron_edit = QPlainTextEdit("\n".join(rule.crons))
        self.cron_edit.setPlaceholderText(
            "minute hour day month weekday, for example\n0 6 * * MON-FRI\n30 18 1,15 * *"
        )
        self.cron_edit.setToolTip(
            "One rule per line: minute hour day-of-month month day-of-week.\n"
            "Weekdays: MON-SUN, or a number (0 or 7 = Sunday, 1 = Monday).\n"
            "A day and a weekday together must both match: 0 6 1-7 * MON runs on the first "
            "Monday of the month."
        )
        self.cron_edit.setMaximumHeight(70)
        self.cron_edit.textChanged.connect(self.changed)
        lay.addWidget(self.cron_edit)

        # Shown when this schedule clashes with one above it (see find_conflicts) or a custom
        # rule in it can't run. It quotes what was typed, so never as rich text.
        self.conflict = QLabel("")
        self.conflict.setObjectName("fieldError")
        self.conflict.setTextFormat(Qt.TextFormat.PlainText)
        self.conflict.setWordWrap(True)
        self.conflict.hide()
        lay.addWidget(self.conflict)

        for t in self._times:
            self._add_pill(t)
        self._sync_empty()
        self._on_kind_changed()

    # -- kinds --

    def _on_kind_changed(self) -> None:
        kind = self.kind.currentData()
        self.weekday_row.setVisible(kind == "weekly")
        self.month_row.setVisible(kind == "monthly")
        self.times_row.setVisible(kind != "cron")
        self.cron_edit.setVisible(kind == "cron")
        self.changed.emit()

    # -- run times --

    def times(self) -> list[str]:
        return list(self._times)

    def _next_free_time(self) -> QTime:
        """A sensible first guess: an hour after the last time, never one already added."""
        if not self._times:
            return QTime(6, 0)
        hour, minute = (int(x) for x in self._times[-1].split(":"))
        for step in range(1, 25):
            candidate = QTime((hour + step) % 24, minute)
            if candidate.toString("HH:mm") not in self._times:
                return candidate
        return QTime(6, 0)

    def open_time_picker(self) -> _TimePopover:
        if self.popover is None:
            self.popover = _TimePopover(self)
        self.popover.open_for(self.add_time_button, self._next_free_time())
        return self.popover

    def add_time(self, t: str) -> bool:
        """Add run time ``t`` ("HH:MM"); False when the schedule already has it."""
        if t in self._times:
            return False
        self._times.append(t)
        self._times.sort()
        pill = self._add_pill(t)
        self._sync_empty()
        flash(pill)  # show where it landed
        self.changed.emit()
        return True

    def remove_time(self, t: str) -> None:
        if t not in self._times:
            return
        self._times.remove(t)
        pill = self._pills.pop(t)
        self._flow.removeWidget(pill)
        pill.hide()
        pill.deleteLater()
        self._sync_empty()
        self.changed.emit()

    def pill(self, t: str) -> _TimePill | None:
        return self._pills.get(t)

    def _add_pill(self, t: str) -> _TimePill:
        pill = _TimePill(t)
        pill.remove_requested.connect(self.remove_time)
        self._pills[t] = pill
        # Kept in time order, before the "No run times" label and the Add button.
        self._flow.insertWidget(self._times.index(t), pill)
        self._pill_box.updateGeometry()
        return pill

    def _sync_empty(self) -> None:
        self.no_times.setVisible(not self._times)
        self._flow.invalidate()

    def set_conflict(self, message: str) -> None:
        """Outline the card in red with ``message`` inside it ("" clears)."""
        if self.conflict.text() == message:
            return
        self.conflict.setText(message)
        self.conflict.setVisible(bool(message))
        self.setProperty("invalid", bool(message))
        repolish(self)

    def to_rule(self) -> ScheduleRule:
        kind = self.kind.currentData()
        if kind == "cron":
            # Without what a paste brings along unseen: everything here would read past it, but
            # the service refuses to save a rule with six parts.
            lines = cron_rules.visible(self.cron_edit.toPlainText()).splitlines()
            return ScheduleRule(kind="cron", crons=[line for line in lines if line.strip()])
        return ScheduleRule(
            kind=kind,
            times=self.times(),
            weekdays=[d for d, toggle in self.weekday_checks.items() if toggle.isChecked()],
            month_days=_parse_month_days(self.month_days.text()) if kind == "monthly" else [],
        )


class ScheduleWidget(QWidget):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[_RuleRow] = []
        self._build()
        self._reorder = Reorder(self, self.rows)
        self._reorder.moved.connect(self.move_rule)

    # -- construction ------------------------------------------------------------

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.summary = QLabel("")
        self.summary.setObjectName("scheduleOverview")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.manual_hint = QLabel(
            "Manual — this job only runs when you click Run. Add a schedule to run it "
            "automatically; add more than one to combine them (e.g. daily, plus Sunday at "
            "another time)."
        )
        self.manual_hint.setProperty("muted", True)
        self.manual_hint.setWordWrap(True)
        layout.addWidget(self.manual_hint)
        zone_hint = QLabel(
            "Times use the ReportFlow server’s local time (24-hour clock). "
            "Each schedule adds runs; overlapping runs are not allowed."
        )
        zone_hint.setProperty("muted", True)
        zone_hint.setWordWrap(True)
        layout.addWidget(zone_hint)

        self._rules_lay = QVBoxLayout()
        self._rules_lay.setSpacing(10)
        layout.addLayout(self._rules_lay)

        add = Button(
            "+ Add schedule",
            variant="dashed",
            tooltip="Add a daily, weekly, monthly or custom schedule to this job.",
        )
        add.clicked.connect(lambda *_: self.add_rule(ScheduleRule(kind="daily")))
        add_row = QHBoxLayout()
        add_row.addWidget(add)
        add_row.addStretch()
        layout.addLayout(add_row)

        self._update_summary()

    # -- behavior ----------------------------------------------------------------

    def add_rule(self, rule: ScheduleRule) -> _RuleRow:
        row = _RuleRow(rule, self)
        row.changed.connect(self._update_summary)
        row.remove_requested.connect(self._remove_row)
        self._rows.append(row)
        self._rules_lay.addWidget(row)
        # The grip sits beside the rule's kind, its first line.
        self._reorder.attach(row, inset=2, centre_on=row.kind.geometry)
        self._reorder.keys(row, partial(self._index_of, row))
        self._update_summary()
        return row

    def _index_of(self, row: _RuleRow) -> int:
        return self._rows.index(row) if row in self._rows else -1

    def move_rule(self, source: int, target: int) -> None:
        """Rules are saved, listed and summarised in this order."""
        if not (0 <= source < len(self._rows) and 0 <= target < len(self._rows)):
            return
        row = self._rows.pop(source)
        self._rows.insert(target, row)
        self._rules_lay.removeWidget(row)
        self._rules_lay.insertWidget(target, row)
        self._update_summary()
        self._reorder.refresh()
        flash(row, times=1)

    def _remove_row(self, row: _RuleRow) -> None:
        if row in self._rows:
            self._rows.remove(row)
            self._rules_lay.removeWidget(row)
            row.hide()  # until deleteLater runs, it must not count as a row (or catch drops)
            row.deleteLater()
        self._update_summary()
        self._reorder.refresh()

    def _update_summary(self) -> None:
        self.manual_hint.setVisible(not self._rows)
        clashes = self._show_conflicts()
        self.changed.emit()
        if clashes:
            self.summary.setText(
                "Two schedules would run the job at the same moment — fix the one outlined "
                "in red below."
            )
            self._set_summary_state("warning")
            return
        try:
            crons = self.to_crons()
        except ValueError as e:
            self.summary.setText(f"Check schedule: {e}")
            self._set_summary_state("warning")
            return
        self._set_summary_state("")
        self.summary.setText(describe(crons) if crons else "Manual only — no scheduled runs")

    def _show_conflicts(self, *, typing_too: bool = False) -> int:
        """Mark each schedule that clashes with one above it, or holds a custom rule that can't
        run; returns how many clash. A rule still being typed isn't marked yet — the overview
        already says what it lacks — unless ``typing_too`` (Save)."""
        rules: list[ScheduleRule] = []
        rows: list[_RuleRow] = []
        for row in self._rows:
            try:
                rules.append(row.to_rule())
                rows.append(row)
            except ValueError:
                row.set_conflict("")  # its own problem is reported by the summary
        found = {c.rule: c.message for c in find_conflicts(rules)}
        for i, row in enumerate(rows):
            half_typed = row.cron_edit.hasFocus() and not row.conflict.text() and not typing_too
            own = "" if half_typed else problem_lines(cron_rules.problems(rules[i].crons))
            row.set_conflict(found.get(i) or own)
        return len(found)

    def mark_problems(self) -> None:
        """Outline every schedule that can't be saved, also one that is still being typed."""
        self._show_conflicts(typing_too=True)

    def problem_row(self) -> _RuleRow | None:
        """The first schedule outlined in red, if any."""
        return next((row for row in self._rows if row.conflict.text()), None)

    def reveal_problem(self) -> None:
        """Scroll the first outlined schedule into view and focus what has to change in it: a
        custom schedule's rules, any other's kind."""
        row = self.problem_row()
        if row is None:
            return
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if isinstance(parent, QScrollArea):
            parent.ensureWidgetVisible(row, 0, 24)
        (row.cron_edit if row.kind.currentData() == "cron" else row.kind).setFocus()

    def _set_summary_state(self, state: str) -> None:
        self.summary.setProperty("state", state)
        self.summary.style().unpolish(self.summary)
        self.summary.style().polish(self.summary)

    # -- public API ----------------------------------------------------------------

    def rows(self) -> list[_RuleRow]:
        return list(self._rows)

    def to_rules(self) -> list[ScheduleRule]:
        return [row.to_rule() for row in self._rows]

    def to_crons(self) -> list[str]:
        """Compile every rule; raises ValueError with a user-facing message."""
        return compile_rules(self.to_rules())

    def on_screen(self) -> list[str]:
        """The cards as they stand, right or wrong (never raises): what the editor compares to
        see whether anything was changed while :meth:`to_crons` refuses them."""
        return [
            repr(
                (
                    row.kind.currentData(),
                    row.times(),
                    [day for day, toggle in row.weekday_checks.items() if toggle.isChecked()],
                    row.month_days.text(),
                    row.cron_edit.toPlainText(),
                )
            )
            for row in self._rows
        ]

    def load(self, crons: list[str]) -> None:
        for row in list(self._rows):
            self._remove_row(row)
        for rule in parse_crons(crons):
            self.add_rule(rule)
        self._update_summary()
