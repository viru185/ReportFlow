"""Settings dialog: SMTP (incl. password), the support address, app settings, groups."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable
from typing import Any

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressDialog,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from reportflow.ui.api_client import ApiClient, ApiError
from reportflow.ui.assets import asset_icon
from reportflow.ui.feedback import (
    FormDialog,
    InlineNotice,
    clear_field_error,
    mark_tab_errors,
    repolish,
    set_field_error,
    toast,
)
from reportflow.ui.group_editor import group_name_problem
from reportflow.ui.kit import Button, ListWidget, SpinBox, WrapLabel, set_variant
from reportflow.ui.recipient_field import RecipientField, RecipientSet
from reportflow.ui.suggestions import jobs_using_group, known_addresses
from reportflow.ui.widgets import scroll_page, space_layout
from reportflow.ui.windows.config_problem import NOT_NOW, config_problem

# After an account change the service exits and Windows starts it again under the new
# logon; wait this long for it to answer as that account before telling the user.
_RESTART_WAIT_SECONDS = 60.0
_RESTART_POLL_MS = 2000

NOT_LOADED = "Not available: the settings couldn't be loaded. Close this window and open it again."


def _user_part(account: str) -> str:
    # A local ".\user" comes back as "MACHINE\user": compare the user name only.
    return account.rsplit("\\", 1)[-1].strip().casefold()


def _addin_labels(addins: Iterable[dict[str, Any]]) -> list[str]:
    """Each PI add-in once, in the service's order ("PI DataLink (64-bit Excel)", …)."""
    return list(dict.fromkeys(str(a.get("label") or a["name"]) for a in addins))


def _set_tone(label: QLabel, tone: str) -> None:
    """Colour a status line: "danger", "warning", "success", or "" for the normal colour."""
    label.setProperty("tone", tone)
    repolish(label)


def _split_csv(text: str) -> list[str]:
    return [p.strip() for p in text.replace(";", ",").split(",") if p.strip()]


class SettingsDialog(FormDialog):
    def __init__(
        self,
        api: ApiClient,
        parent: QWidget | None = None,
        *,
        focus_service_account: bool = False,
    ) -> None:
        super().__init__(parent, settings_key="settings")
        self._api = api
        self.setWindowTitle("Settings")
        self.setMinimumWidth(620)
        self.resize(800, 680)
        self._config_unreadable = False
        self._not_loaded = ""  # why these are standard values, not the settings
        self._build()
        self._load()
        if focus_service_account:
            self.settings_tabs.setCurrentIndex(2)
            self.account_user.setFocus()
        self.finish_form(self._save_button_widget)
        if self._config_unreadable or self._not_loaded:
            # For as long as this window is open: once the file is repaired (or the service is
            # back), saving the standard values shown here would replace the real settings.
            if self._not_loaded:
                self.config_notice.setText(self._not_loaded)
            self.config_notice.show()
            self._save_button_widget.setEnabled(False)
            self._save_button_widget.setToolTip(NOT_LOADED if self._not_loaded else NOT_NOW)

    # -- construction ------------------------------------------------------------

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        self.config_notice = WrapLabel(
            "ReportFlow can't read its settings file. These are standard values, not your "
            "settings, and nothing can be saved here. The dashboard says what to do."
        )
        self.config_notice.setTextFormat(Qt.TextFormat.PlainText)
        self.config_notice.setProperty("banner", "danger")
        self.config_notice.hide()
        layout.addWidget(self.config_notice)

        # SMTP
        smtp_box = QGroupBox("Email server (SMTP)")
        smtp_form = QFormLayout(smtp_box)
        self.smtp_host = QLineEdit()
        self.smtp_host.setToolTip("Your mail server's hostname, e.g. smtp.company.com.")
        self.smtp_port = SpinBox()
        self.smtp_port.setRange(1, 65535)
        self.smtp_port.setValue(587)
        self.smtp_port.setToolTip("587 for STARTTLS (typical), 465 for SSL, 25 for plain.")
        self.smtp_starttls = QCheckBox("Use STARTTLS")
        self.smtp_starttls.setToolTip("Upgrade the connection to TLS (recommended, port 587).")
        self.smtp_ssl = QCheckBox("Use SSL")
        self.smtp_ssl.setToolTip("Connect over implicit SSL (port 465).")
        self.smtp_from = QLineEdit()
        self.smtp_from.setToolTip("The From address report emails are sent as.")
        self.smtp_user = QLineEdit()
        self.smtp_user.setToolTip(
            "SMTP login username — leave EMPTY for servers that accept mail without "
            "login (e.g. internal relays on port 25). Login is only attempted when both "
            "a username and a password are set."
        )

        self.smtp_password = QLineEdit()
        self.smtp_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.smtp_password.setPlaceholderText("(unchanged)")
        self.smtp_password.setToolTip(
            "Stored encrypted on this machine (Windows DPAPI) — never in the config file. "
            "Leave blank to keep the current password."
        )
        self._pw_toggle = self.smtp_password.addAction(
            asset_icon("eye.svg"), QLineEdit.ActionPosition.TrailingPosition
        )
        self._pw_toggle.setToolTip("Show/hide the password while typing.")
        self._pw_toggle.setCheckable(True)
        self._pw_toggle.toggled.connect(self._toggle_password_visible)
        self.password_status = QLabel("")
        self.password_status.setProperty("muted", True)
        clear_pw = Button("Clear stored password")
        clear_pw.clicked.connect(self._clear_password)
        pw_row = QHBoxLayout()
        pw_row.addWidget(self.smtp_password)
        pw_row.addWidget(clear_pw)

        tls_row = QHBoxLayout()
        tls_row.addWidget(self.smtp_starttls)
        tls_row.addWidget(self.smtp_ssl)
        tls_row.addStretch()

        test_btn = Button(
            "Test connection",
            tooltip="Connect to the SMTP server with these settings (and log in when a "
            "username is set) to verify they work — no email is sent.",
        )
        test_btn.clicked.connect(self._test_connection)
        test_row = QHBoxLayout()
        test_row.addWidget(test_btn)
        test_row.addStretch()

        smtp_form.addRow("Host", self.smtp_host)
        smtp_form.addRow("Port", self.smtp_port)
        smtp_form.addRow("", tls_row)
        smtp_form.addRow("From address", self.smtp_from)
        smtp_form.addRow("Username", self.smtp_user)
        smtp_form.addRow("Password", pw_row)
        smtp_form.addRow("", self.password_status)
        smtp_form.addRow("", test_row)

        # Recipients
        # Test runs email each job's own Test recipients (a job can't be saved without
        # them), so there is no global "test recipients" fallback any more.
        rcpt_box = QGroupBox("Alerts and support")
        rcpt_form = QFormLayout(rcpt_box)
        # 0.17: the only switch for failure alerts — who gets them is each job's Test
        # recipients, so there is nothing else to set.
        self.failure_alerts = QCheckBox("Email a job's Test recipients when a scheduled run fails")
        self.failure_alerts.setToolTip(
            "When a scheduled run fails, the job's Test recipients get one email saying what\n"
            "happened and what to do, and another when it works again. The same problem is\n"
            "not repeated within a day. Production recipients never get these."
        )
        rcpt_form.addRow("Failure alerts", self.failure_alerts)
        self.dev_recipients = QLineEdit()
        self.dev_recipients.setToolTip(
            "Receives the diagnostic log bundles sent from File → Send logs to support. "
            "Comma-separated."
        )
        rcpt_form.addRow("Support email", self.dev_recipients)

        # App settings
        app_box = QGroupBox("Application")
        app_form = QFormLayout(app_box)
        self.max_concurrency = SpinBox()
        self.max_concurrency.setRange(1, 32)
        self.max_concurrency.setToolTip("Maximum number of jobs allowed to run at the same time.")
        self.default_timeout = SpinBox()
        self.default_timeout.setRange(1, 24 * 60)
        self.default_timeout.setSuffix(" min")
        self.default_timeout.setToolTip(
            "The longest a run may take when its job leaves Time limit at Default. When it "
            "is reached the run is stopped and marked Timed out — raise it (here, or per job "
            "in Edit → Advanced) for big reports that pull a lot of PI data."
        )
        self.log_retention = SpinBox()
        self.log_retention.setRange(1, 365)
        self.log_retention.setSuffix(" days")
        self.log_retention.setToolTip("How long rolling log files are kept.")
        self.check_updates = QCheckBox("Check for updates when the app starts")
        self.check_updates.setToolTip(
            "Silently checks GitHub for a newer version on startup (skipped when offline). "
            "Updates are only ever installed when you click Update."
        )
        self.debug_logging = QCheckBox("Enable debug logging (verbose)")
        self.debug_logging.setToolTip(
            "Writes much more detail to the service, worker, and app log files — useful "
            "when troubleshooting with support. Applies to the service immediately; the "
            "app picks it up on next start."
        )
        app_form.addRow("Max parallel runs", self.max_concurrency)
        app_form.addRow("Default time limit", self.default_timeout)
        app_form.addRow("Log retention", self.log_retention)
        app_form.addRow("", self.check_updates)
        app_form.addRow("", self.debug_logging)

        # Service account — set the Windows user the service (and its Excel workers) run as.
        # PI DataLink and other add-ins only load under a real user, never LocalSystem.
        account_box = QGroupBox("Service account (PI DataLink)")
        account_form = QFormLayout(account_box)
        self.service_account = QLabel("")
        self.service_account.setWordWrap(True)
        self.service_account.setToolTip(
            "The Windows account the ReportFlow service currently runs as."
        )
        self.account_user = QLineEdit()
        self.account_user.textEdited.connect(lambda *_: clear_field_error(self.account_user))
        self.account_user.setPlaceholderText("DOMAIN\\user or .\\user")
        self.account_user.setToolTip(
            "A Windows account that has PI DataLink installed and PI access. Use DOMAIN\\user "
            "for a domain account, or .\\user for a local one."
        )
        use_current = Button(
            "Use current Windows user",
            tooltip="Fill in the account you are logged in as right now.",
        )
        use_current.clicked.connect(self._fill_current_user)
        user_row = QHBoxLayout()
        user_row.addWidget(self.account_user)
        user_row.addWidget(use_current)

        self.account_password = QLineEdit()
        self.account_password.textEdited.connect(
            lambda *_: clear_field_error(self.account_password)
        )
        self.account_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.account_password.setToolTip(
            "The account's Windows password. It is validated with Windows and passed straight "
            "to the service configuration — never written to the config file."
        )
        apply_account = Button(
            "Validate && apply",
            variant="primary",
            tooltip="Check the credentials with Windows, then reconfigure the service to run "
            "as this account and restart it. No reinstall or admin prompt needed.",
        )
        apply_account.clicked.connect(self._apply_service_account)
        apply_row = QHBoxLayout()
        apply_row.addStretch()
        apply_row.addWidget(apply_account)

        account_hint = QLabel(
            "Updates preserve the existing service account. Changing it here is a separate "
            "operation: Validate & apply restarts the service. Save does not change the account."
        )
        account_hint.setWordWrap(True)
        account_hint.setProperty("muted", True)
        # PI DataLink loads only for an account that trusts it (a desktop user accepts a
        # one-time prompt a service account never sees) and whose Excel hasn't switched it off
        # after a crash (its Disabled Items list). Either way PI cells silently keep their
        # last-saved values. One button fixes both.
        # A WrapLabel: above a row of controls in this form, a plain wrapped QLabel would be
        # laid out at a guessed height (see kit.WrapLabel).
        self.pi_trust_status = WrapLabel("")
        fix_pi = Button(
            "Fix PI DataLink",
            tooltip="Makes Excel load PI DataLink for the service account: records the trust "
            "a desktop user gives on its one-time prompt, and takes PI add-ins off Excel's "
            "Disabled Items list (where Excel puts an add-in after crashing while loading "
            "it). Only for the PI add-ins an administrator installed; nothing else changes.",
        )
        fix_pi.clicked.connect(self._fix_pi_datalink)
        # 0.17: the same fix before every run, by itself (saved with Save; off by default).
        self.auto_fix_pi = QCheckBox("Fix automatically before each run")
        self.auto_fix_pi.setToolTip(
            "Before each run starts Excel, ReportFlow checks PI DataLink for the service "
            "account and does what Fix PI DataLink does — only when something needs fixing. "
            "The run's warnings say when it fixed something."
        )
        self.auto_fix_pi.toggled.connect(lambda _on: self._render_pi_status())
        fix_row = QHBoxLayout()
        fix_row.setSpacing(16)
        fix_row.addWidget(fix_pi)
        fix_row.addWidget(self.auto_fix_pi)
        fix_row.addStretch(1)
        trust_row = QVBoxLayout()
        trust_row.setSpacing(10)
        trust_row.addWidget(self.pi_trust_status)
        trust_row.addLayout(fix_row)

        account_form.addRow(account_hint)
        account_form.addRow("Runs as", self.service_account)
        account_form.addRow("User", user_row)
        account_form.addRow("Password", self.account_password)
        account_form.addRow("", apply_row)
        account_form.addRow("PI DataLink", trust_row)

        groups_box = self._build_email_groups()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self._save_button_widget = buttons.button(QDialogButtonBox.StandardButton.Save)
        set_variant(self._save_button_widget, "primary")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        self.settings_tabs = QTabWidget()
        for form in (smtp_form, rcpt_form, app_form, account_form, self._group_form):
            space_layout(form)
        for spin in (
            self.smtp_port,
            self.max_concurrency,
            self.default_timeout,
            self.log_retention,
        ):
            spin.setMaximumWidth(220)
        for title, boxes in (
            ("Email", [smtp_box, rcpt_box]),
            ("Application", [app_box]),
            ("Service account", [account_box]),
            # Last, so "Service account" keeps its index (focus_service_account).
            ("Email groups", [groups_box]),
        ):
            page = QWidget()
            page_layout = QVBoxLayout(page)
            for box in boxes:
                page_layout.addWidget(box)
            page_layout.addStretch()
            space_layout(page_layout)
            self.settings_tabs.addTab(scroll_page(page), title)
        layout.addWidget(self.settings_tabs)
        layout.addLayout(self.footer_with_help(buttons))
        space_layout(layout)

    def _build_email_groups(self) -> QGroupBox:
        """A named list of addresses a job can put in To/Cc/Bcc instead of each address."""
        box = QGroupBox("Email groups")
        outer = QVBoxLayout(box)
        hint = QLabel(
            "Give a list of addresses a name, then use that name in any job's To, Cc or Bcc. "
            "Change the group here and every job that uses it follows. Someone who is in two "
            "groups on the same email still gets it once."
        )
        hint.setWordWrap(True)
        hint.setProperty("muted", True)
        outer.addWidget(hint)

        row = QHBoxLayout()
        left = QVBoxLayout()
        self.group_list = ListWidget()
        self.group_list.setMinimumWidth(200)
        self.group_list.currentRowChanged.connect(self._show_group)
        new_group = Button("+ New group", variant="dashed")
        new_group.clicked.connect(self._new_group)
        self.delete_group = Button("Delete", variant="danger")
        self.delete_group.clicked.connect(self._delete_group)
        group_buttons = QHBoxLayout()
        group_buttons.addWidget(new_group)
        group_buttons.addWidget(self.delete_group)
        left.addWidget(self.group_list)
        left.addLayout(group_buttons)

        right = QWidget()
        self._group_form = QFormLayout(right)
        self.group_name = QLineEdit()
        self.group_name.setPlaceholderText("e.g. Plant managers")
        self.group_name.textEdited.connect(self._group_name_edited)
        self.group_name.textEdited.connect(lambda *_: clear_field_error(self.group_name))
        self.group_members = RecipientField(
            allow_groups=False, placeholder="Type or paste addresses…"
        )
        self.group_members.setToolTip(
            "The group's addresses. Type to search addresses the app already knows; Enter, "
            "Tab, comma or semicolon adds it, and a pasted list is split."
        )
        self.group_members.changed.connect(self._group_members_edited)
        self.group_members.changed.connect(lambda: clear_field_error(self.group_members))
        self.group_notice = InlineNotice()
        self._members_set = RecipientSet(
            {"Members": self.group_members},
            notice=self.group_notice,
            single_name="this group",
        )
        self.group_used = QLabel("")
        self.group_used.setWordWrap(True)
        self.group_used.setProperty("muted", True)
        self._group_form.addRow("Name", self.group_name)
        self._group_form.addRow("Members", self.group_members)
        self._group_form.addRow("", self.group_notice)
        self._group_form.addRow("", self.group_used)
        row.addLayout(left)
        row.addWidget(right, 1)
        outer.addLayout(row)
        self._groups: list[dict[str, Any]] = []
        self._groups_changed = False
        self._show_group(-1)
        return box

    def _load_email_groups(self, cfg: dict[str, Any]) -> None:
        self._config = cfg
        self._groups = [
            {"name": g["name"], "members": list(g.get("members") or []), "original": g["name"]}
            for g in (cfg.get("email") or {}).get("groups") or []
        ]
        self._members_set.set_addresses(known_addresses(cfg))
        self._groups_changed = False
        self._refresh_group_list(0 if self._groups else -1)

    def _refresh_group_list(self, select: int) -> None:
        self.group_list.blockSignals(True)
        self.group_list.clear()
        for g in self._groups:
            self.group_list.addItem(f"{g['name'] or '(unnamed)'}  ({len(g['members'])})")
        self.group_list.blockSignals(False)
        self.group_list.setCurrentRow(select)
        self._show_group(select)

    def _current_group(self) -> dict[str, Any] | None:
        row = self.group_list.currentRow()
        return self._groups[row] if 0 <= row < len(self._groups) else None

    def _show_group(self, row: int) -> None:
        group = self._groups[row] if 0 <= row < len(self._groups) else None
        for widget in (self.group_name, self.group_members, self.delete_group):
            widget.setEnabled(group is not None)
        self._showing_group = True
        self.group_name.setText(group["name"] if group else "")
        self.group_members.set_value(group["members"] if group else [])
        self._showing_group = False
        if group is None:
            self.group_used.setText("")
            return
        used = jobs_using_group(self._config, group["original"]) if group["original"] else []
        self.group_used.setText(
            f"Used by {len(used)} job{'s' if len(used) != 1 else ''}: {', '.join(used)}"
            if used
            else "Not used by any job yet."
        )

    def _group_name_edited(self, text: str) -> None:
        group = self._current_group()
        if group is not None:
            group["name"] = text.strip()
            self._groups_changed = True
            item = self.group_list.currentItem()
            if item is not None:
                item.setText(f"{group['name'] or '(unnamed)'}  ({len(group['members'])})")

    def _group_members_edited(self) -> None:
        group = self._current_group()
        if group is None or getattr(self, "_showing_group", False):
            return
        group["members"] = self.group_members.emails()
        self._groups_changed = True
        item = self.group_list.currentItem()
        if item is not None:
            item.setText(f"{group['name'] or '(unnamed)'}  ({len(group['members'])})")

    def _new_group(self) -> None:
        self._groups.append({"name": "", "members": [], "original": None})
        self._groups_changed = True
        self._refresh_group_list(len(self._groups) - 1)
        self.group_name.setFocus()

    def _delete_group(self) -> None:
        group = self._current_group()
        if group is None:
            return
        used = jobs_using_group(self._config, group["original"]) if group["original"] else []
        if used:
            self.group_notice.show_notice(
                f"{group['original']} is used by {', '.join(used)} — remove it from "
                "those jobs first, so their emails don't lose recipients.",
                "warning",
                timeout_ms=10000,
            )
            return
        confirm = QMessageBox.question(
            self, "Email groups", f"Delete the email group {group['name'] or '(unnamed)'!r}?"
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        row = self.group_list.currentRow()
        del self._groups[row]
        self._groups_changed = True
        self._refresh_group_list(min(row, len(self._groups) - 1))

    def _email_groups_problem(self) -> str | None:
        found = self._email_groups_issue()
        return found[0] if found else None

    def _email_groups_issue(self) -> tuple[str, int, QWidget] | None:
        """The first email-group problem: (message, group row, field to fix)."""
        problem = self.group_members.commit_pending() if self._current_group() else None
        if problem:
            return problem, self.group_list.currentRow(), self.group_members
        names: list[str] = []
        for row, g in enumerate(self._groups):
            name_problem = group_name_problem(g["name"], names)
            if name_problem:
                return name_problem, row, self.group_name
            names.append(g["name"])
            if not g["members"]:
                return "Add at least one address.", row, self.group_members
        return None

    def _email_groups_payload(self) -> list[dict[str, Any]]:
        return [
            {
                "name": g["name"],
                "members": g["members"],
                "renamed_from": g["original"]
                if g["original"] and g["original"] != g["name"]
                else None,
            }
            for g in self._groups
        ]

    # -- data --------------------------------------------------------------------

    def _load(self) -> None:
        try:
            # Asked first: this call also makes the service take a repaired file up, so what
            # get_config() then returns are the real settings unless it says otherwise.
            self._config_unreadable = config_problem(self._api.system_status()) is not None
            cfg = self._api.get_config()
            pw_set = self._api.smtp_password_status()
        except ApiError as e:
            self._not_loaded = (
                f"The settings couldn't be loaded: {e}\nThese are standard values, not your "
                "settings, and nothing can be saved here. Close this window and open it again "
                "once the ReportFlow service is running."
            )
            return
        smtp = cfg.get("smtp", {})
        self.smtp_host.setText(smtp.get("host", ""))
        self.smtp_port.setValue(int(smtp.get("port", 587)))
        self.smtp_starttls.setChecked(bool(smtp.get("use_starttls", True)))
        self.smtp_ssl.setChecked(bool(smtp.get("use_ssl", False)))
        self.smtp_from.setText(smtp.get("from_address", ""))
        self.smtp_user.setText(smtp.get("username") or "")

        test = cfg.get("test", {})
        self.dev_recipients.setText(", ".join(test.get("developer_bundle_recipients", [])))

        app_cfg = cfg.get("app", {})
        self.max_concurrency.setValue(int(app_cfg.get("max_global_concurrency", 4)))
        # Stored in seconds; edited in minutes (rounded up so a limit never shrinks).
        self.default_timeout.setValue(-(-int(app_cfg.get("default_timeout_seconds", 900)) // 60))
        self.log_retention.setValue(int(app_cfg.get("log_retention_days", 30)))

        ui_cfg = cfg.get("ui", {})
        self.check_updates.setChecked(bool(ui_cfg.get("check_updates_on_startup", False)))
        self.debug_logging.setChecked(bool(app_cfg.get("debug_logging", False)))
        self.auto_fix_pi.setChecked(bool(app_cfg.get("auto_fix_pi_datalink", False)))
        self.failure_alerts.setChecked(bool(app_cfg.get("failure_alerts", True)))

        self._app_section_base: dict[str, Any] = app_cfg
        self._ui_section_base: dict[str, Any] = ui_cfg
        self._load_email_groups(cfg)
        self.password_status.setText(
            "A password is currently stored." if pw_set else "No password stored yet."
        )

        self._show_service_account()
        self._show_pi_trust()

    def _show_service_account(self) -> None:
        try:
            status = self._api.system_status()
        except ApiError:
            status = {}
        account = status.get("service_account") or "unknown"
        if status.get("service_account_is_system"):
            self.service_account.setText(
                f"⚠ {account} (LocalSystem) — PI DataLink and other add-ins will NOT load. "
                "Run scripts/set-service-account.ps1 as admin to switch to a PI-enabled user."
            )
            _set_tone(self.service_account, "danger")
        else:
            self.service_account.setText(account)
            _set_tone(self.service_account, "")

    def _show_pi_trust(self) -> None:
        try:
            status = self._api.pi_trust_status()
        except ApiError:
            self._pi_status = None
            self.pi_trust_status.setText("Unknown — the service is not reachable.")
            return
        self._pi_status = status
        self._render_pi_status()

    def _render_pi_status(self) -> None:
        """The PI DataLink line, from the last status the service gave — re-worded when the
        auto-fix tick changes (no new request)."""
        status = getattr(self, "_pi_status", None)
        if status is None:
            return
        addins = status.get("addins") or []
        account = status.get("account") or "the service account"
        if not addins:
            self.pi_trust_status.setText("No PI add-ins are installed on this machine.")
            _set_tone(self.pi_trust_status, "")
            return
        problems = []
        disabled = [str(n) for n in status.get("disabled") or []]
        if disabled:
            problems.append(f"switched off by Excel after a crash: {', '.join(disabled)}")
        missing = _addin_labels(a for a in addins if not a.get("trusted"))
        if missing:
            problems.append(f"not trusted: {', '.join(missing)}")
        if problems and self.auto_fix_pi.isChecked():
            saved = bool(getattr(self, "_app_section_base", {}).get("auto_fix_pi_datalink"))
            when = "The next run fixes this by itself" + ("" if saved else " once you Save")
            self.pi_trust_status.setText(
                f"⚠ For {account} — {'; '.join(problems)}. {when}, or click Fix PI DataLink now."
            )
            _set_tone(self.pi_trust_status, "warning")
        elif problems:
            self.pi_trust_status.setText(
                f"⚠ For {account} — {'; '.join(problems)}. PI cells will keep their last-saved "
                "values until you click Fix PI DataLink."
            )
            _set_tone(self.pi_trust_status, "danger")
        else:
            names = ", ".join(_addin_labels(addins))
            self.pi_trust_status.setText(f"✓ Trusted and enabled for {account}: {names}")
            _set_tone(self.pi_trust_status, "success")

    def _fix_pi_datalink(self) -> None:
        try:
            resp = self._api.fix_pi_datalink()
        except ApiError as e:
            toast(self, f"Couldn't fix PI DataLink: {e}", "error")
            return
        results = resp.get("results") or []
        reenabled = [str(n) for n in resp.get("reenabled") or []]
        not_reenabled = [str(p) for p in resp.get("reenable_failed") or []]
        if not results and not reenabled and not not_reenabled:
            toast(self, "No PI add-ins are installed on this machine.", "info")
            return
        account = resp.get("account", "the service account")
        self._show_pi_trust()
        failed = not_reenabled or any(str(r["result"]).startswith("failed") for r in results)
        if failed:
            # Something couldn't be fixed: the details matter, so they stay readable.
            lines = [f"• {r.get('label') or r['name']}: {r['result']}" for r in results]
            lines += [f"• {n}: switched on again in Excel" for n in reenabled]
            lines += [f"• {p} (still switched off in Excel)" for p in not_reenabled]
            QMessageBox.warning(
                self,
                "Fix PI DataLink",
                f"For {account}:\n" + "\n".join(lines) + "\n\nRun a Build only to confirm PI "
                "DataLink connects.",
            )
            return
        done = []
        if results:
            done.append(f"trusted {', '.join(_addin_labels(results))}")
        if reenabled:
            done.append(f"switched {', '.join(reenabled)} back on in Excel")
        toast(
            self,
            f"Fixed for {account}: {'; '.join(done)}. Run a Build only to confirm PI DataLink "
            "connects.",
            "success",
        )

    def _fill_current_user(self) -> None:
        domain = os.environ.get("USERDOMAIN", "")
        user = os.environ.get("USERNAME", "")
        self.account_user.setText(f"{domain}\\{user}".strip("\\") if user else "")
        self.account_password.setFocus()

    def _apply_service_account(self) -> None:
        user = self.account_user.text().strip()
        password = self.account_password.text()
        clear_field_error(self.account_user)
        clear_field_error(self.account_password)
        if not user or not password:
            if not user:
                set_field_error(
                    self.account_user, "Enter the account, as DOMAIN\\user.", "settings"
                )
            if not password:
                set_field_error(self.account_password, "Enter the account's password.", "settings")
            (self.account_user if not user else self.account_password).setFocus()
            return
        confirm = QMessageBox.question(
            self,
            "Set service account",
            f"Validate {user!r} and reconfigure the ReportFlow service to run as it?\n\n"
            "The service will restart, briefly interrupting any running job.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            resp = self._api.set_service_account(user, password)
        except ApiError as e:
            QMessageBox.warning(self, "Service account", str(e))
            return
        self.account_password.clear()
        account = str(resp.get("account") or user)
        if self._wait_for_account(account):
            self._show_service_account()
            self._show_pi_trust()
            toast(
                self,
                f"The service is now running as {account}. Run a Build only to confirm "
                "PI DataLink connects.",
                "success",
            )
        else:
            QMessageBox.warning(
                self,
                "Service account",
                f"The account was changed to {account}, but the service hasn't come back "
                "as that account yet.\n\nRestart the 'ReportFlow' service (Windows Services) "
                "to finish switching.",
            )

    def _wait_for_account(self, account: str) -> bool:
        """Poll the service until it answers as ``account`` — True — or the wait runs out."""
        progress = QProgressDialog(
            f"Restarting the ReportFlow service as {account}…", "", 0, 0, self
        )
        progress.setWindowTitle("Service account")
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.show()
        deadline = time.monotonic() + _RESTART_WAIT_SECONDS
        want = _user_part(account)
        loop = QEventLoop(self)
        outcome = {"ok": False}

        def poll() -> None:
            try:
                status = self._api.system_status(quiet=True)  # down while it restarts
                running = str(status.get("service_account") or "")
            except ApiError:
                running = ""  # down while Windows restarts it — keep waiting
            except Exception:  # noqa: BLE001 — the wait must always end at its deadline
                running = ""
            if running and _user_part(running) == want:
                outcome["ok"] = True
                loop.quit()
            elif time.monotonic() >= deadline:
                loop.quit()

        # The first poll comes a full interval later: the service only exits after ~1.5 s.
        timer = QTimer(self)
        timer.timeout.connect(poll)
        timer.start(_RESTART_POLL_MS)
        loop.exec()
        timer.stop()
        progress.close()
        return outcome["ok"]

    def _save(self) -> None:
        if self._config_unreadable or self._not_loaded:
            return  # (the button is off as well) these are not the settings
        for field in (self.group_name, self.group_members):
            clear_field_error(field)
        mark_tab_errors(self.settings_tabs, set())
        issue = self._email_groups_issue()
        if issue:
            # Shown on the field itself, with a dot on the tab — no OK popup.
            message, row, widget = issue
            tab = self.settings_tabs.count() - 1
            self.settings_tabs.setCurrentIndex(tab)
            if row >= 0 and row != self.group_list.currentRow():
                self.group_list.setCurrentRow(row)
            set_field_error(widget, message, "groups")
            mark_tab_errors(self.settings_tabs, {tab})
            widget.setFocus()
            return
        sections = self._sections()
        try:
            self._api.update_settings(sections)
            if self._groups_changed:
                self._api.put_email_groups(self._email_groups_payload())
            password = self.smtp_password.text()
            if password:
                self._api.set_smtp_password(password)
        except ApiError as e:
            QMessageBox.warning(self, "Save failed", str(e))
            return
        self.accept()

    # -- form behaviour (FormDialog) --
    _HELP_FOR_TAB = ("settings", "settings", "pidatalink", "groups")

    def help_anchor(self) -> str | None:
        index = self.settings_tabs.currentIndex()
        return self._HELP_FOR_TAB[index] if 0 <= index < len(self._HELP_FOR_TAB) else None

    def save_form(self) -> None:
        self._save()

    def dirty_key(self) -> str:
        """What Save would store. Of the SMTP password only WHETHER one was typed counts —
        a password never goes into the snapshot. The service-account fields are applied by
        their own button, so they are not part of Save."""
        return json.dumps(
            {
                "sections": self._sections(),
                "groups": self._email_groups_payload(),
                "typed_member": self.group_members.edit.text().strip(),
                "password_typed": bool(self.smtp_password.text()),
            },
            sort_keys=True,
            default=str,
        )

    def _sections(self) -> dict[str, Any]:
        return {
            "smtp": self._smtp_form_values(),
            "test": {
                "developer_bundle_recipients": _split_csv(self.dev_recipients.text()),
            },
            "app": {
                **getattr(self, "_app_section_base", {}),
                "max_global_concurrency": self.max_concurrency.value(),
                "default_timeout_seconds": self.default_timeout.value() * 60,
                "log_retention_days": self.log_retention.value(),
                "debug_logging": self.debug_logging.isChecked(),
                "auto_fix_pi_datalink": self.auto_fix_pi.isChecked(),
                "failure_alerts": self.failure_alerts.isChecked(),
            },
            "ui": {
                **getattr(self, "_ui_section_base", {}),
                "check_updates_on_startup": self.check_updates.isChecked(),
            },
        }

    def _toggle_password_visible(self, show: bool) -> None:
        self.smtp_password.setEchoMode(
            QLineEdit.EchoMode.Normal if show else QLineEdit.EchoMode.Password
        )

    def _smtp_form_values(self) -> dict[str, Any]:
        return {
            "host": self.smtp_host.text().strip(),
            "port": self.smtp_port.value(),
            "use_starttls": self.smtp_starttls.isChecked(),
            "use_ssl": self.smtp_ssl.isChecked(),
            "from_address": self.smtp_from.text().strip(),
            "username": self.smtp_user.text().strip() or None,
        }

    def _test_connection(self) -> None:
        payload = {**self._smtp_form_values(), "password": self.smtp_password.text() or None}
        try:
            self._api.smtp_test(payload)
        except ApiError as e:
            QMessageBox.warning(self, "SMTP test failed", str(e))
            return
        toast(self, "Connected — these SMTP settings work.", "success")

    def _clear_password(self) -> None:
        confirm = QMessageBox.question(self, "Clear password", "Remove the stored SMTP password?")
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            self._api.clear_smtp_password()
        except ApiError as e:
            toast(self, f"Couldn't clear the password: {e}", "error")
            return
        toast(self, "The stored SMTP password was removed.", "success")
        self.password_status.setText("No password stored yet.")
        self.smtp_password.clear()
