"""Email tests against a local aiosmtpd server (no real SMTP, no Excel)."""

from __future__ import annotations

import email
import email.header
import email.policy
import socket
from email.message import Message

import pytest
from aiosmtpd.controller import Controller

from reportflow.core.config.models import (
    AppConfig,
    JobConfig,
    Recipients,
    SmtpConfig,
    TestSettings,
)
from reportflow.core.email import (
    refused_text,
    refused_warning,
    render_email,
    resolve_recipients,
    send_report,
)
from reportflow.core.email.render import html_to_text


class _Capture:
    def __init__(self):
        self.envelopes = []

    async def handle_DATA(self, server, session, envelope):
        self.envelopes.append((list(envelope.rcpt_tos), envelope.content))
        return "250 OK"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def smtp_server():
    handler = _Capture()
    port = _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    try:
        yield handler, port
    finally:
        controller.stop()


def _config(port: int) -> AppConfig:
    cfg = AppConfig(
        smtp=SmtpConfig(
            host="127.0.0.1",
            port=port,
            use_starttls=False,
            use_ssl=False,
            from_address="reportflow@corp.example.com",
            username="",
        ),
        test=TestSettings(),
    )
    return cfg


def _job() -> JobConfig:
    return JobConfig(
        name="daily",
        input_excel_path="C:/t.xlsx",
        output_dir="C:/out",
        sheet_names=["Summary"],
        subject="Daily Report",
        prod=Recipients(to=["boss@corp.example.com"], cc=["ops@corp.example.com"]),
        test=Recipients(
            to=["dev@corp.example.com"],
            cc=["qa@corp.example.com"],
            bcc=["audit@corp.example.com"],
        ),
    )


def _ctx():
    return {
        "job_name": "daily",
        "subject": "Daily Report",
        "status": "success",
        "run_id": "r1",
        "started_at": "s",
        "finished_at": "f",
        "duration_seconds": 1,
        "sheet_names": ["Summary"],
        "hostname": "H",
        "is_test": True,
    }


def test_resolve_recipients_guard():
    cfg = _config(25)
    job = _job()
    assert resolve_recipients(job, cfg, is_test=True).to == ["dev@corp.example.com"]
    assert resolve_recipients(job, cfg, is_test=False).to == ["boss@corp.example.com"]


def test_render_and_text_alternative():
    html = render_email("<p>Hello {{ job_name }}</p>", {"job_name": "daily"})
    assert "Hello daily" in html
    assert html_to_text("<p>Hi</p><br>there") == "Hi\n\nthere"


def test_test_run_goes_only_to_test_recipients(smtp_server, tmp_path):
    handler, port = smtp_server
    xlsx = tmp_path / "out.xlsx"
    xlsx.write_bytes(b"PK\x03\x04fake-xlsx")
    pdf = tmp_path / "Summary.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    envelope, refused = send_report(_config(port), _job(), _ctx(), [xlsx, pdf], is_test=True)

    assert refused == {}
    assert set(envelope) == {
        "dev@corp.example.com",
        "qa@corp.example.com",
        "audit@corp.example.com",
    }
    assert "boss@corp.example.com" not in envelope  # never leak to prod

    rcpts, content = handler.envelopes[0]
    assert set(rcpts) == set(envelope)  # BCC IS in the envelope

    msg: Message = email.message_from_bytes(content)
    assert msg["To"] == "dev@corp.example.com"
    assert msg["Cc"] == "qa@corp.example.com"
    assert msg["Bcc"] is None  # BCC is NOT a header
    assert msg["Subject"] == "[TEST] Daily Report"

    parts = {p.get_content_type() for p in msg.walk()}
    assert "text/plain" in parts and "text/html" in parts
    filenames = {p.get_filename() for p in msg.walk() if p.get_filename()}
    assert filenames == {"out.xlsx", "Summary.pdf"}


def test_prod_run_uses_prod_recipients(smtp_server, tmp_path):
    handler, port = smtp_server
    envelope, _refused = send_report(_config(port), _job(), _ctx(), [], is_test=False)
    assert set(envelope) == {"boss@corp.example.com", "ops@corp.example.com"}
    msg = email.message_from_bytes(handler.envelopes[0][1])
    assert msg["Subject"] == "Daily Report"  # no [TEST] prefix


# -- a mail server that takes the message for some addresses only (0.17.1) ------------------


class _Picky(_Capture):
    """Doesn't know the addresses in ``unknown``."""

    def __init__(self, *unknown: str, answer: str = "550 5.1.1 user unknown"):
        super().__init__()
        self.unknown, self.answer = unknown, answer

    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        if address in self.unknown:
            return self.answer
        envelope.rcpt_tos.append(address)
        return "250 OK"


@pytest.fixture
def picky_server():
    """Start one with the unknown addresses a test names."""
    controllers = []

    def start(*unknown: str, **over):
        handler, port = _Picky(*unknown, **over), _free_port()
        controller = Controller(handler, hostname="127.0.0.1", port=port)
        controller.start()
        controllers.append(controller)
        return handler, port

    yield start
    for controller in controllers:
        controller.stop()


def test_refused_addresses_are_returned_with_the_servers_answer(picky_server):
    """smtplib only raises when ALL addresses are refused; the rest it merely returns."""
    handler, port = picky_server("qa@corp.example.com", answer="550-5.1.1 no such\r\n550 user")
    sent, refused = send_report(_config(port), _job(), _ctx(), [], is_test=True)
    assert sent == ["dev@corp.example.com", "audit@corp.example.com"]
    assert refused == {"qa@corp.example.com": "550 5.1.1 no such user"}  # one line
    assert handler.envelopes[0][0] == sent


def test_every_address_refused_is_still_an_error(picky_server):
    import smtplib

    handler, port = picky_server("boss@corp.example.com", "ops@corp.example.com")
    with pytest.raises(smtplib.SMTPRecipientsRefused):
        send_report(_config(port), _job(), _ctx(), [], is_test=False)
    assert handler.envelopes == []


def test_an_answer_in_another_encoding_is_still_readable(smtp_server, monkeypatch):
    import smtplib

    _, port = smtp_server
    answers = {"qa@corp.example.com": (550, "Empf\u00e4nger unbekannt; Ende".encode("latin-1"))}
    monkeypatch.setattr(smtplib.SMTP, "sendmail", lambda *a, **k: answers)
    _, refused = send_report(_config(port), _job(), _ctx(), [], is_test=True)
    assert refused["qa@corp.example.com"].startswith("550 Empf")
    assert ";" not in refused_text(refused)  # the run history splits a step's note at it


def test_many_refused_addresses_stay_a_readable_note():
    refused = {f"user{i}@corp.example.com": "550 5.1.1 " + "x" * 900 for i in range(40)}
    text = refused_text(refused)
    assert len(text) < 1000 and text.endswith(") and 35 more")
    warning = refused_warning(refused, 100)
    assert "user4@corp.example.com and 35 more — the email reached 60 of 100 people" in warning


def test_the_support_bundle_reports_only_the_people_who_got_it(picky_server, tmp_path):
    from reportflow.core.email import send_dev_log_bundle

    _, port = picky_server("gone@corp.example.com")
    people = ["dev@corp.example.com", "gone@corp.example.com"]
    cfg = _config(port).model_copy(
        update={"test": TestSettings(developer_bundle_recipients=people)}
    )
    bundle = tmp_path / "logs.zip"
    bundle.write_bytes(b"PK\x03\x04")
    assert send_dev_log_bundle(cfg, bundle, {"hostname": "SERVER1"}) == ["dev@corp.example.com"]


def test_what_is_worth_another_try():
    """A failure alert that couldn't go out is tried again only when the mail server was away."""
    import smtplib

    from reportflow.core.email.sender import MaybeSentError, worth_another_try

    away = [
        ConnectionRefusedError("nobody listening"),
        socket.gaierror(11001, "getaddrinfo failed"),
        TimeoutError("timed out"),
        smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
        smtplib.SMTPConnectError(421, b"too busy"),
        smtplib.SMTPRecipientsRefused({"a@corp.example.com": (450, b"try again later")}),
    ]
    no = [
        smtplib.SMTPAuthenticationError(535, b"5.7.3 Authentication unsuccessful"),
        smtplib.SMTPSenderRefused(550, b"not allowed", "reportflow@corp.example.com"),
        smtplib.SMTPRecipientsRefused(
            {"a@corp.example.com": (450, b"later"), "b@corp.example.com": (550, b"unknown")}
        ),
        smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server."),
        ValueError("a broken group"),
        MaybeSentError("timed out"),
    ]
    assert [worth_another_try(e) for e in away] == [True] * len(away)
    assert [worth_another_try(e) for e in no] == [False] * len(no)


def test_dev_log_bundle_includes_operator_note(smtp_server, tmp_path):
    from reportflow.core.config.models import TestSettings
    from reportflow.core.email import send_dev_log_bundle

    handler, port = smtp_server
    cfg = _config(port).model_copy(
        update={"test": TestSettings(developer_bundle_recipients=["dev@corp.example.com"])}
    )
    bundle = tmp_path / "logs.zip"
    bundle.write_bytes(b"PK\x03\x04")
    context = {"hostname": "SERVER1", "note": "NORTH sheet came out empty"}

    to = send_dev_log_bundle(cfg, bundle, context)

    assert to == ["dev@corp.example.com"]
    msg = email.message_from_bytes(handler.envelopes[0][1], policy=email.policy.default)
    subject = str(email.header.make_header(email.header.decode_header(msg["Subject"])))
    assert "NORTH sheet came out empty" in subject
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "NORTH sheet came out empty" in body


def test_subject_placeholders_are_expanded(smtp_server, tmp_path):
    from datetime import datetime

    from reportflow.core.email.render import date_context

    handler, port = smtp_server
    job = _job().model_copy(update={"subject": "R&D report — {{ today }}"})
    ctx = {**_ctx(), **date_context(datetime(2026, 10, 7, 6, 15))}

    send_report(_config(port), job, ctx, [], is_test=True)

    from email import policy

    msg = email.message_from_bytes(handler.envelopes[0][1], policy=policy.default)
    assert msg["Subject"] == "[TEST] R&D report — 07-Oct-2026"  # not HTML-escaped


def test_new_placeholders_with_formats_in_subject_and_body(smtp_server, tmp_path):
    """0.17: {date:yyyy.mm.dd} works in the subject and the body, beside the old Jinja ones."""
    from datetime import datetime

    from reportflow.core.email.render import date_context

    handler, port = smtp_server
    template = tmp_path / "body.html"
    template.write_text(
        "<p>{{ today }} / {date-1:dd.mm.yyyy} / {month-1:mmmm yyyy} / {job}</p>"
        "<style>p {margin:0}</style>",
        encoding="utf-8",
    )
    subject = "Report {date:yyyy.mm.dd} — {{ today }}"
    job = _job().model_copy(update={"subject": subject, "email_template_path": template})
    ctx = {**_ctx(), **date_context(datetime(2026, 12, 16, 7, 0))}

    send_report(_config(port), job, ctx, [], is_test=True)

    from email import policy

    msg = email.message_from_bytes(handler.envelopes[0][1], policy=policy.default)
    assert msg["Subject"] == "[TEST] Report 2026.12.16 — 16-Dec-2026"
    body = msg.get_body(preferencelist=("html",)).get_content()
    assert "16-Dec-2026 / 15.12.2026 / November 2026 / " in body
    assert "p {margin:0}" in body  # CSS braces are left alone


def test_broken_subject_template_still_sends_as_written():
    from reportflow.core.email.render import render_subject, template_error

    assert render_subject("Report {{ today", {"today": "x"}) == "Report {{ today"
    assert template_error("Report {{ today") is not None
    assert template_error("Report {{ today }}") is None


def test_date_placeholders():
    from datetime import datetime

    from reportflow.core.email.render import date_context

    ctx = date_context(datetime(2026, 3, 1, 6, 15))  # the 1st: previous month is February
    assert ctx["today"] == "01-Mar-2026"
    assert ctx["yesterday"] == "28-Feb-2026"
    assert ctx["now"] == "01-Mar-2026 06:15"
    assert ctx["weekday"] == "Sunday"
    assert ctx["month"] == "March 2026"
    assert ctx["previous_month"] == "February 2026"
    assert ctx["week_number"] == "9"
    assert ctx["run_date"].strftime("%d/%m/%Y") == "01/03/2026"
    jan = date_context(datetime(2026, 1, 1))
    assert jan["previous_month"] == "December 2025" and jan["yesterday"] == "31-Dec-2025"


def test_every_documented_placeholder_has_a_sample_value():
    """The preview (and the Help examples) must never show a blank for a listed placeholder."""
    from reportflow.core.email.render import PLACEHOLDERS, render_email, sample_context

    ctx = sample_context()
    for group, label, token, _ in PLACEHOLDERS:
        if group == "Blocks":
            render_email(token, ctx)  # must at least render
            continue
        assert render_email(token, ctx).strip(), f"{label} ({token}) renders empty"


def test_final_subject_is_shared_by_email_and_preview():
    from reportflow.core.email.render import final_subject, sample_context

    ctx = sample_context(job_name="Daily", is_test=False)
    assert final_subject(None, "Daily", ctx, is_test=False) == "Daily report"
    assert final_subject("R&D {{ job_name }}", "Daily", ctx, is_test=True) == "[TEST] R&D Daily"
    assert sample_context(is_test=False)["stage"] == "Production"
    assert sample_context()["stage"] == "Testing" and sample_context()["is_test"] is True


def test_placeholder_mistakes_are_explained_in_plain_words():
    from reportflow.core.email.render import explain_template_error, template_error

    unfinished = explain_template_error(template_error("Daily — {{ today") or "")
    assert unfinished.startswith("A placeholder is missing its closing }}")
    stray = explain_template_error(template_error("Daily — {{ today }") or "")
    assert "stray }" in stray
    assert explain_template_error("something else entirely") == "something else entirely"


# -- Send test… from the template editor --------------------------------------------------


def test_a_template_test_goes_to_one_address_with_test_in_the_subject(smtp_server):
    from reportflow.core.email.sender import send_template_test

    handler, port = smtp_server
    send_template_test(
        _config(port),
        to="me@corp.example.com",
        template="<html><body><p>Hello {{ job_name }} — {{ today }}</p></body></html>",
        job_name="daily",
        subject="Daily report — {{ today }}",
        is_test=False,  # previewing Production still says [TEST]: it IS a test
    )
    rcpts, content = handler.envelopes[0]
    assert rcpts == ["me@corp.example.com"]
    msg = email.message_from_bytes(content, policy=email.policy.default)
    assert msg["Subject"].startswith("[TEST] Daily report — ")
    html = msg.get_body(("html",)).get_content()
    assert "Hello daily" in html and "This is a test of the email template" in html
    assert not list(msg.iter_attachments())


def test_a_template_test_explains_what_the_user_can_fix():
    from reportflow.core.email.sender import send_template_test

    no_server = AppConfig(smtp=SmtpConfig(host="", port=25), test=TestSettings())
    with pytest.raises(ValueError, match="email server isn't set up"):
        send_template_test(no_server, to="me@x.com", template="<p>x</p>", job_name="daily")
    with pytest.raises(ValueError, match="template has an error"):
        send_template_test(_config(25), to="me@x.com", template="{{ broken", job_name="d")
