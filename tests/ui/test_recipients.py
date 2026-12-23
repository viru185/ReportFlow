"""Recipient chips and lists: × only, Enter, one person once per list, focused suggestions."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt

from reportflow.ui.recipient_field import GROUP, GROUP_PREFIX, RecipientField, RecipientSet

from .test_ui import FakeApi, _groups_config, _type

GROUPS = {
    "Plant leads": ["a@corp.example.com", "b@corp.example.com"],
    "Energy team": ["b@corp.example.com", "c@corp.example.com"],
}
KNOWN = [
    "a@corp.example.com",
    "b@corp.example.com",
    "c@corp.example.com",
    "boss@corp.example.com",
    "ops@corp.example.com",
]


@pytest.fixture
def prod(qtbot):
    from reportflow.ui.feedback import InlineNotice

    to, cc, bcc = RecipientField(), RecipientField(), RecipientField()
    for box in (to, cc, bcc):
        qtbot.addWidget(box)
    notice = InlineNotice()
    qtbot.addWidget(notice)
    rs = RecipientSet(
        {"To": to, "Cc": cc, "Bcc": bcc}, groups=GROUPS, addresses=KNOWN, notice=notice
    )
    return rs, to, cc, bcc, notice


def test_only_the_x_removes_a_chip(qtbot, prod):
    _rs, to, *_ = prod
    to.show()
    _type(to, "boss@corp.example.com")
    chip = to.chip("email", "boss@corp.example.com")
    qtbot.mouseClick(chip.label, Qt.MouseButton.LeftButton, pos=QPoint(4, 4))
    assert to.emails() == ["boss@corp.example.com"]  # the body does nothing
    qtbot.mouseClick(chip.close_button, Qt.MouseButton.LeftButton)
    assert to.emails() == []
    # The × can't take keyboard focus, so it can never become a dialog's default button.
    assert chip.close_button.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_enter_adds_the_typed_address_and_is_consumed(qtbot, prod):
    _rs, to, *_ = prod
    to.edit.setText("ops@corp.example.com")
    qtbot.keyClick(to.edit, Qt.Key.Key_Return)
    assert to.emails() == ["ops@corp.example.com"] and to.edit.text() == ""


def test_a_person_already_in_the_list_is_refused_with_a_note(qtbot, prod):
    _rs, to, cc, _bcc, notice = prod
    _type(to, "boss@corp.example.com")
    _type(cc, "BOSS@corp.example.com")
    assert cc.emails() == []
    assert notice.plain == "BOSS@corp.example.com is already in To."
    # The chip it points at flashes.
    assert to.chip("email", "boss@corp.example.com").property("flash") is True


def test_an_address_a_group_covers_is_refused(qtbot, prod):
    _rs, to, cc, _bcc, notice = prod
    _type(to, "Plant leads")
    _type(cc, "a@corp.example.com")
    assert cc.emails() == []
    assert notice.plain == "a@corp.example.com is already in the group Plant leads (To)."


def test_adding_a_group_takes_over_the_people_it_covers_with_undo(qtbot, prod):
    _rs, to, cc, bcc, notice = prod
    _type(cc, "a@corp.example.com, ops@corp.example.com")
    _type(bcc, "b@corp.example.com")
    _type(to, "Plant leads")
    assert to.groups() == ["Plant leads"]
    assert cc.emails() == ["ops@corp.example.com"] and bcc.emails() == []
    assert notice.plain.startswith("Removed a@corp.example.com, b@corp.example.com")
    notice.linkActivated.emit("action")  # Undo
    assert to.groups() == []
    # 0.15: Undo puts people back where they were, not at the end.
    assert cc.emails() == ["a@corp.example.com", "ops@corp.example.com"]
    assert bcc.emails() == ["b@corp.example.com"]


def test_a_group_added_lower_down_never_demotes_someone_from_to(qtbot, prod):
    _rs, to, _cc, bcc, notice = prod
    _type(to, "a@corp.example.com")
    _type(bcc, "Plant leads")
    assert to.emails() == ["a@corp.example.com"]  # stays in To
    assert bcc.groups() == ["Plant leads"]
    assert "a@corp.example.com stays in To" in notice.plain


def test_suggestions_offer_only_what_is_not_in_the_list(qtbot, prod):
    _rs, to, cc, *_ = prod
    assert f"{GROUP_PREFIX}Plant leads" in cc.choices()
    _type(to, "Plant leads, ops@corp.example.com")
    for box in (to, cc):
        choices = box.choices()
        assert f"{GROUP_PREFIX}Plant leads" not in choices  # already used
        assert "ops@corp.example.com" not in choices  # already a chip
        assert "a@corp.example.com" not in choices  # covered by the group
        assert "c@corp.example.com" in choices
    # Removing the group offers its people again.
    to._remove_token(GROUP, "Plant leads")
    assert "a@corp.example.com" in cc.choices()


def test_loading_a_saved_overlap_leaves_it_untouched(qtbot, prod):
    _rs, to, cc, *_ = prod
    to.set_value([], ["Plant leads"])
    cc.set_value(["a@corp.example.com"])
    assert cc.emails() == ["a@corp.example.com"]  # the rules only apply to new adds


def test_invalid_text_keeps_the_fields_own_tooltip_afterwards(qtbot):
    field = RecipientField()
    qtbot.addWidget(field)
    field.setToolTip("Production To — required.")
    assert _type(field, "nope")
    assert "Not a known" in field.toolTip()
    field.edit.setText("")
    field._set_invalid(False)
    assert field.toolTip() == "Production To — required."


# -- in the dialogs -------------------------------------------------------------------


def test_enter_in_a_recipient_box_never_closes_the_job_editor(qtbot):
    from reportflow.ui.windows.job_editor import JobEditorDialog

    api = FakeApi()
    api.get_config = lambda: {**FakeApi().get_config(), **_groups_config()}
    dlg = JobEditorDialog(api)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)
    dlg.prod_to.edit.setText("boss@corp.example.com")
    qtbot.keyClick(dlg.prod_to.edit, Qt.Key.Key_Return)
    qtbot.keyClick(dlg.prod_to.edit, Qt.Key.Key_Return)  # again, on the empty box
    assert dlg.isVisible() and dlg.result() == 0
    assert dlg.prod_to.emails() == ["boss@corp.example.com"]


def test_settings_group_members_enter_and_duplicates(qtbot):
    from reportflow.ui.windows.settings_dialog import SettingsDialog

    api = FakeApi()
    api.get_config = lambda: {**FakeApi().get_config(), **_groups_config()}
    dlg = SettingsDialog(api)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)
    dlg.settings_tabs.setCurrentIndex(dlg.settings_tabs.count() - 1)
    members = dlg.group_members
    members.edit.setText("new@corp.example.com")
    qtbot.keyClick(members.edit, Qt.Key.Key_Return)  # used to press Save and close Settings
    assert dlg.isVisible() and "new@corp.example.com" in members.emails()
    _type(members, "a@corp.example.com")  # already a member of "Plant leads"
    assert dlg.group_notice.plain == "a@corp.example.com is already in this group."
    assert "a@corp.example.com" not in members.choices()


def test_a_successful_add_clears_an_old_note(qtbot, prod):
    _rs, to, cc, _bcc, notice = prod
    _type(to, "boss@corp.example.com")
    _type(cc, "boss@corp.example.com")
    assert notice.plain
    _type(cc, "ops@corp.example.com")
    assert notice.plain == ""


def test_group_suggestions_are_listed_by_name_with_an_icon(qtbot, prod):
    _rs, to, *_ = prod
    model = to._completer.model()
    names = [model.index(i, 0).data() for i in range(model.rowCount())]
    assert "Plant leads" in names  # no emoji prefix in the list
    row = names.index("Plant leads")
    assert model.index(row, 0).data(Qt.ItemDataRole.DecorationRole) is not None
    to._on_completed("Plant leads")  # picking it by name adds the group
    assert to.groups() == ["Plant leads"]


# -- picking from the suggestion list (the 0.13 "one Enter adds two people" bug) ----------

SIMILAR = [
    "maria.oconnell@office.example.com",
    "maria.oconnell@mail.example.com",
    "marianne@corp.example.com",
]


@pytest.fixture
def typing(qtbot):
    """A To box offering three similar addresses, with "mari" typed and suggestions open."""
    from reportflow.ui.feedback import InlineNotice

    to, cc = RecipientField(), RecipientField()
    notice = InlineNotice()
    for widget in (to, cc, notice):
        qtbot.addWidget(widget)
    RecipientSet({"To": to, "Cc": cc}, groups=GROUPS, addresses=SIMILAR, notice=notice)
    to.show()
    qtbot.waitExposed(to)
    to.edit.setFocus()
    qtbot.keyClicks(to.edit, "mari")
    popup = to._completer.popup()
    qtbot.waitUntil(popup.isVisible, timeout=2000)
    return to, popup


def test_one_enter_adds_exactly_the_highlighted_suggestion(qtbot, typing):
    to, popup = typing
    qtbot.keyClick(popup, Qt.Key.Key_Down)  # highlight the first: office
    qtbot.keyClick(popup, Qt.Key.Key_Return)
    assert to.emails() == ["maria.oconnell@office.example.com"]  # not the mail one as well
    assert to.edit.text() == "" and not popup.isVisible()


def test_enter_with_nothing_highlighted_adds_the_first_match(qtbot, typing):
    to, popup = typing
    assert not popup.currentIndex().isValid()
    # The first row is drawn highlighted, so the user can see what Enter will add.
    delegate = popup.itemDelegate()
    first = popup.model().index(0, 0)
    assert delegate.is_highlighted(
        popup.viewOptions() if hasattr(popup, "viewOptions") else _opt(), first
    )
    qtbot.keyClick(popup, Qt.Key.Key_Return)
    assert to.emails() == ["maria.oconnell@office.example.com"]


LOOKALIKES = [
    "anita.shah@corp.example.com",
    "brian.smith@corp.example.com",
    "it-ops@corp.example.com",
    "nita.shah@corp.example.com",
    "ops@corp.example.com",
    "raj@corp.example.comm",
    "sales@corp.example.com.au",
    "zoe@corp.example.co.in",
]


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Tab])
@pytest.mark.parametrize(
    ("typed", "added"),
    [
        # A whole address is that address, though the list shows others that contain it ...
        ("ian.smith@corp.example.com", "ian.smith@corp.example.com"),
        ("nita.shah@corp.example.com", "nita.shah@corp.example.com"),
        ("Ops@Corp.example.com", "ops@corp.example.com"),
        ("sales@corp.example.com", "sales@corp.example.com"),
        # ... and so is a group's whole name (listed after "Night Ops").
        ("ops", {"group": "Ops"}),
        # An address on its way to a known one is completed; a part of a name finds the first.
        ("nita.shah@corp", "nita.shah@corp.example.com"),
        ("nita.shah@corp.exa", "nita.shah@corp.example.com"),
        ("zoe@corp.example.co", "zoe@corp.example.co.in"),
        ("raj@corp.example.com", "raj@corp.example.com"),  # not the mistyped one in the list
        ("shah", "anita.shah@corp.example.com"),
        ("@corp", "anita.shah@corp.example.com"),
    ],
)
def test_a_lookalike_is_never_added_for_what_was_typed(qtbot, typed, added, key):
    to = RecipientField()
    qtbot.addWidget(to)
    groups = {"Night Ops": ["n@corp.example.com"], "Ops": ["o@corp.example.com"]}
    RecipientSet({"To": to}, groups=groups, addresses=LOOKALIKES)
    to.show()
    qtbot.waitExposed(to)
    to.edit.setFocus()
    qtbot.keyClicks(to.edit, typed)
    popup = to._completer.popup()
    qtbot.waitUntil(popup.isVisible, timeout=2000)
    lit = _highlighted(popup)
    qtbot.keyClick(popup, key)
    assert to.entries() == [added] and to.edit.text() == ""
    # The list never points at anyone else: what is highlighted is what was added.
    name = added["group"] if isinstance(added, dict) else added
    assert lit == ([name] if name in [*LOOKALIKES, *groups] else [])


def test_someone_already_in_the_list_is_not_swapped_for_a_lookalike(qtbot):
    from reportflow.ui.feedback import InlineNotice

    to, cc, notice = RecipientField(), RecipientField(), InlineNotice()
    for widget in (to, cc, notice):
        qtbot.addWidget(widget)
    RecipientSet({"To": to, "Cc": cc}, addresses=LOOKALIKES, notice=notice)
    to.set_entries(["nita.shah@corp.example.com"])
    cc.show()
    qtbot.waitExposed(cc)
    cc.edit.setFocus()
    qtbot.keyClicks(cc.edit, "nita.shah@corp.example.com")
    popup = cc._completer.popup()
    qtbot.waitUntil(popup.isVisible, timeout=2000)  # it offers Anita only: Nita is in To
    assert _highlighted(popup) == []
    qtbot.keyClick(popup, Qt.Key.Key_Return)
    assert cc.entries() == [] and "already in To" in notice.plain


def test_the_arrow_keys_still_pick_a_lookalike(qtbot):
    to = RecipientField()
    qtbot.addWidget(to)
    RecipientSet({"To": to}, addresses=LOOKALIKES)
    to.show()
    qtbot.waitExposed(to)
    to.edit.setFocus()
    qtbot.keyClicks(to.edit, "ian.smith@corp.example.com")
    popup = to._completer.popup()
    qtbot.waitUntil(popup.isVisible, timeout=2000)
    qtbot.keyClick(popup, Qt.Key.Key_Down)
    assert _highlighted(popup) == ["brian.smith@corp.example.com"]
    qtbot.keyClick(popup, Qt.Key.Key_Return)
    assert to.emails() == ["brian.smith@corp.example.com"]


def _painted(popup) -> list[str]:
    """The suggestions that look highlighted on the screen: the accent pill is there."""
    from PySide6.QtGui import QColor

    from reportflow.ui.style import ACCENT

    shot, model, lit = popup.viewport().grab(), popup.model(), []
    image, ratio = shot.toImage(), shot.devicePixelRatio()
    for i in range(model.rowCount()):
        rect = popup.visualRect(model.index(i, 0))
        x, y = rect.left() + 4, rect.center().y()
        if popup.viewport().rect().contains(x, y):
            color = image.pixelColor(int(x * ratio), int(y * ratio))
            lit += [model.index(i, 0).data()] if color == QColor(ACCENT) else []
    return lit


def test_one_suggestion_is_lit_and_an_arrow_key_moves_it(qtbot, monkeypatch):
    to = RecipientField()
    qtbot.addWidget(to)
    who = ["o@corp.example.com"]
    groups = {"Day Ops": who, "Night Ops": who, "Ops": who}
    RecipientSet({"To": to}, groups=groups)
    to.show()
    qtbot.waitExposed(to)
    to.edit.setFocus()
    qtbot.keyClicks(to.edit, "Ops")
    popup = to._completer.popup()
    qtbot.waitUntil(lambda: popup.isVisible() and _painted(popup) == ["Ops"], timeout=2000)
    repainted = []
    monkeypatch.setattr(popup.viewport(), "update", lambda *a: repainted.append(a))
    qtbot.keyClick(popup, Qt.Key.Key_Down)  # the first row; "Ops" is not next to it
    assert repainted == [()] and _painted(popup) == ["Day Ops"]


def test_the_suggestion_enter_adds_is_scrolled_into_view(qtbot):
    to = RecipientField()
    qtbot.addWidget(to)
    others = [f"{name}smith@corp.example.com" for name in "abcdefghijklmnop"]
    RecipientSet({"To": to}, addresses=[*others, "smith@corp.example.com"])
    to.show()
    qtbot.waitExposed(to)
    to.edit.setFocus()
    qtbot.keyClicks(to.edit, "smith@")
    popup = to._completer.popup()
    qtbot.waitUntil(popup.isVisible, timeout=2000)
    qtbot.waitUntil(lambda: _painted(popup) == ["smith@corp.example.com"], timeout=2000)


def test_tab_picks_too_and_the_list_then_offers_the_rest(qtbot, typing):
    to, popup = typing
    qtbot.keyClick(popup, Qt.Key.Key_Down)
    qtbot.keyClick(popup, Qt.Key.Key_Down)  # mail
    qtbot.keyClick(popup, Qt.Key.Key_Tab)
    assert to.emails() == ["maria.oconnell@mail.example.com"]
    assert "maria.oconnell@mail.example.com" not in to.choices()


def test_leaving_the_box_adds_a_typed_address(qtbot, prod):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QFocusEvent
    from PySide6.QtWidgets import QApplication

    _rs, to, *_ = prod
    to.edit.setText("late@corp.example.com")
    # Offscreen windows are never active, so send the focus change the user would cause.
    QApplication.sendEvent(
        to.edit, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason)
    )
    assert to.emails() == ["late@corp.example.com"]
    # Switching to another window keeps the half-typed text as it is.
    to.edit.setText("half@")
    QApplication.sendEvent(
        to.edit, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.ActiveWindowFocusReason)
    )
    assert to.edit.text() == "half@" and not to.property("invalid")


def test_double_clicking_a_group_chip_asks_to_edit_it(qtbot, prod):
    _rs, to, *_ = prod
    to.show()
    _type(to, "Plant leads")
    asked: list[str] = []
    to.group_edit_requested.connect(asked.append)
    chip = to.chip(GROUP, "Plant leads")
    qtbot.mouseDClick(chip.label, Qt.MouseButton.LeftButton)
    assert asked == ["Plant leads"]
    assert "Double-click to edit" in chip.toolTip()


def test_a_renamed_group_keeps_its_place(qtbot, prod):
    _rs, to, *_ = prod
    _type(to, "boss@corp.example.com")
    _type(to, "Plant leads")
    _type(to, "ops@corp.example.com")
    to.rename_group("Plant leads", "Plant managers")
    assert [v for _k, v in to._tokens] == [
        "boss@corp.example.com",
        "Plant managers",
        "ops@corp.example.com",
    ]


def _opt():
    from PySide6.QtWidgets import QStyleOptionViewItem

    return QStyleOptionViewItem()


def _highlighted(popup) -> list[str]:
    """The suggestions drawn highlighted."""
    model = popup.model()
    rows = [model.index(i, 0) for i in range(model.rowCount())]
    return [row.data() for row in rows if popup.itemDelegate().is_highlighted(_opt(), row)]
