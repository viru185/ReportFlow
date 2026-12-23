"""API smoke tests via FastAPI TestClient + fake worker (no Excel, no real SMTP)."""

from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from fastapi.testclient import TestClient
from loguru import logger

from reportflow.core import paths
from reportflow.core.config.loader import load_config, save_config
from reportflow.core.config.models import AppConfig, AppSettings, SmtpConfig, TestSettings
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunRecord, RunTrigger
from reportflow.service.api import ServiceState, create_app
from reportflow.service.api import app as app_module

from .inflight import queued_run

FAKE = str(Path(__file__).parent / "fake_worker.py")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "success")
    # Pre-seed a config whose SMTP points at a refused port so any email attempt fails fast.
    save_config(
        AppConfig(
            smtp=SmtpConfig(host="127.0.0.1", port=1, use_starttls=False, username=""),
            test=TestSettings(),
        )
    )
    state = ServiceState(worker_command=[sys.executable, FAKE])
    app = create_app(state)
    with TestClient(app) as c:
        yield c, tmp_path


def _make_wb(path: Path) -> None:
    wb = openpyxl.Workbook()
    wb.active.title = "Summary"
    wb.create_sheet("Detail")
    wb.save(path)


def _job_payload(tmp_path: Path) -> dict:
    return {
        "name": "daily",
        "input_excel_path": str(tmp_path / "t.xlsx"),
        "output_dir": str(tmp_path / "out"),
        "output_name": "{run_id}",
        "sheet_names": ["Summary", "Detail"],
        "prod": {"to": ["boss@corp.example.com"]},
        "test": {"to": ["dev@corp.example.com"]},
    }


def test_health_and_status(client):
    c, _ = client
    assert c.get("/health").json()["status"] == "ok"
    assert "version" in c.get("/system/status").json()


def test_workbook_sheet_discovery(client):
    c, tmp_path = client
    wb = tmp_path / "t.xlsx"
    _make_wb(wb)
    resp = c.post("/workbook/sheets", json={"path": str(wb)})
    assert resp.status_code == 200
    assert resp.json()["sheets"] == ["Summary", "Detail"]


def test_workbook_missing_returns_404_and_says_why(client):
    c, tmp_path = client
    resp = c.post("/workbook/sheets", json={"path": str(tmp_path / "nope.xlsx")})
    # 404 = the file isn't there (for the service's account); the editor shows that
    # differently from a file it can't open (400) or a service that is down.
    assert resp.status_code == 404
    assert "full network path" in resp.json()["detail"]


def test_workbook_that_is_not_excel_returns_400(client):
    c, tmp_path = client
    bad = tmp_path / "bad.xlsx"
    bad.write_text("not a workbook", encoding="utf-8")
    resp = c.post("/workbook/sheets", json={"path": str(bad)})
    assert resp.status_code == 400


def test_job_crud_and_uniqueness(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    payload = _job_payload(tmp_path)

    assert c.post("/jobs", json=payload).status_code == 201
    assert c.post("/jobs", json=payload).status_code == 409  # duplicate
    assert any(j["name"] == "daily" for j in c.get("/jobs").json())

    payload["notes"] = "edited"
    assert c.put("/jobs/daily", json=payload).status_code == 200
    assert c.get("/jobs/daily").json()["job"]["notes"] == "edited"

    assert c.delete("/jobs/daily").status_code == 200
    assert c.get("/jobs/daily").status_code == 404


def test_run_now_completes(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))

    run_id = c.post("/jobs/daily/run").json()["run_id"]

    status = None
    for _ in range(50):
        status = c.get(f"/runs/{run_id}").json()["status"]
        if status != "running":
            break
        time.sleep(0.2)
    assert status == "success"

    runs = c.get("/runs", params={"job": "daily"}).json()
    assert runs and runs[0]["run_id"] == run_id
    assert c.get(f"/runs/{run_id}/log").status_code == 200

    # The card's "open last report" source: the summary points at the produced file.
    summary = next(j for j in c.get("/jobs").json() if j["name"] == "daily")
    assert summary["last_output_xlsx"] and Path(summary["last_output_xlsx"]).exists()


def test_summary_reports_next_run_for_scheduled_jobs(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    payload = dict(_job_payload(tmp_path), schedule_crons=["0 6 * * *"])
    c.post("/jobs", json=payload)

    summary = next(j for j in c.get("/jobs").json() if j["name"] == "daily")
    assert summary["next_run_at"]  # scheduler knows the next fire time

    # Disabling unschedules -> no next run.
    payload["enabled"] = False
    c.put("/jobs/daily", json=payload)
    summary = next(j for j in c.get("/jobs").json() if j["name"] == "daily")
    assert summary["next_run_at"] is None


def test_a_schedule_rule_that_cant_run_is_refused_in_plain_words(client):
    """It used to be saved (201) and then never start the job, without a word on screen."""
    from datetime import datetime

    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    good = dict(_job_payload(tmp_path), schedule_crons=["0 6 * * 1"])
    bad = dict(good, schedule_crons=["0 6 * * 1", "0 25 * * *"])
    says = "“0 25 * * *” — the hour (2nd part) must be 0-23, not “25”."

    refused = c.post("/jobs", json=bad)
    assert (refused.status_code, refused.json()["detail"]) == (400, says)
    assert c.get("/jobs").json() == []

    assert c.post("/jobs", json=good).status_code == 201
    refused = c.put("/jobs/daily", json=bad)
    assert (refused.status_code, refused.json()["detail"]) == (400, says)
    refused = c.put("/jobs/daily", json=dict(good, schedule_crons=["0 6 31 2 *"]))
    assert refused.status_code == 400 and "no day 31 in month 2" in refused.json()["detail"]

    [summary] = c.get("/jobs").json()
    assert summary["schedule_crons"] == ["0 6 * * 1"] and summary["schedule_problems"] == []
    assert datetime.fromisoformat(summary["next_run_at"]).strftime("%a") == "Mon"  # 1 = Monday


def test_a_job_saved_with_a_bad_rule_keeps_taking_every_other_change(client):
    """0.17.0 saved any rule. Such a job must load, say what is wrong and stay usable: only
    rules that are new are checked, or pausing it would fail too."""
    from reportflow.core.config.loader import load_config
    from reportflow.core.config.models import JobConfig

    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    svc = c.app.state.svc
    rules = ["0 25 * * *", "0 6 * * MON", "0 6 ? * *"]
    stored = dict(_job_payload(tmp_path), schedule_crons=rules)
    other = dict(_job_payload(tmp_path), name="other", schedule_crons=["0 7 * * *"])
    svc.save_jobs([JobConfig.model_validate(stored), JobConfig.model_validate(other)])
    assert [j.name for j in load_config().jobs] == ["daily", "other"]  # one rule, not every job

    def summary(name="daily"):
        return next(j for j in c.get("/jobs").json() if j["name"] == name)

    hour, question = summary()["schedule_problems"]
    assert "the hour (2nd part) must be 0-23" in hour and "write * instead of ?" in question
    assert summary()["next_run_at"]  # the good rule still runs
    assert summary("other")["schedule_problems"] == []

    def change(**fields):
        job = c.get("/jobs/daily").json()["job"]
        return c.put("/jobs/daily", json={**job, **fields})

    assert change(enabled=False).status_code == 200  # Pause
    assert len(summary()["schedule_problems"]) == 2 and summary()["next_run_at"] is None
    assert change(enabled=True).status_code == 200  # Resume
    assert change(notes="edited").status_code == 200
    assert change(schedule_crons=rules[:2]).status_code == 200  # dropping a rule
    assert c.post("/jobs/daily/stage", json={"stage": "live"}).status_code == 200
    assert c.post("/jobs/reorder", json={"names": ["other", "daily"]}).status_code == 200
    assert c.put("/jobs/daily/email-template", json={"content": "<p>x</p>"}).status_code == 200
    assert change(schedule_crons=["0 25 * * *", "0 26 * * *"]).status_code == 400  # a new one
    assert change(name="renamed").status_code == 200
    assert len(summary("renamed")["schedule_problems"]) == 1

    job = c.get("/jobs/renamed").json()["job"]
    fixed = c.put("/jobs/renamed", json={**job, "schedule_crons": ["0 5 * * *"]})
    assert fixed.status_code == 200 and summary("renamed")["schedule_problems"] == []
    assert c.delete("/jobs/renamed").status_code == 200


def _wait_done(c, run_id: str) -> str:
    for _ in range(50):
        status = c.get(f"/runs/{run_id}").json()["status"]
        if status != "running":
            return status
        time.sleep(0.2)
    return "running"


def test_dry_run_completes_without_email(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))

    run_id = c.post("/jobs/daily/dry-run").json()["run_id"]
    assert _wait_done(c, run_id) == "success"

    # The run is saved as finished first, its email note a moment later.
    rec = _wait_for(lambda: (r := c.get(f"/runs/{run_id}").json())["email_note"] and r)
    assert rec["trigger"] == "dry_run"
    assert rec["email_sent"] is False
    assert rec["email_note"] == "not sent — build only"


def test_new_job_starts_in_testing_and_run_is_test_flagged(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))

    assert c.get("/jobs/daily").json()["job"]["stage"] == "testing"
    summary = next(j for j in c.get("/jobs").json() if j["name"] == "daily")
    assert summary["stage"] == "testing"
    assert summary["prod_recipients"] == ["boss@corp.example.com"]

    run_id = c.post("/jobs/daily/run").json()["run_id"]
    _wait_done(c, run_id)
    assert c.get(f"/runs/{run_id}").json()["is_test"] is True  # stage decides


def test_stage_endpoint_promotes_and_persists(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))

    resp = c.post("/jobs/daily/stage", json={"stage": "live"})
    assert resp.status_code == 200 and resp.json()["stage"] == "live"
    assert c.get("/jobs/daily").json()["job"]["stage"] == "live"

    # Demote works too, and bad values are rejected.
    assert c.post("/jobs/daily/stage", json={"stage": "testing"}).status_code == 200
    assert c.post("/jobs/daily/stage", json={"stage": "nope"}).status_code == 422


def test_legacy_test_endpoint_removed(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))
    assert c.post("/jobs/daily/test").status_code in (404, 405)


def test_purge_logs_endpoint(client):
    c, _ = client
    from reportflow.core import paths

    stale = paths.runs_dir() / "stalerun"
    stale.mkdir(parents=True)
    (stale / "worker.log").write_text("x", encoding="utf-8")

    # Validation: must pass a window or all=true.
    assert c.post("/system/purge-logs", json={}).status_code == 400

    resp = c.post("/system/purge-logs", json={"all": True})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["run_dirs"] >= 1
    assert not stale.exists()


def test_export_logs_writes_zip(client):
    c, _ = client
    resp = c.post("/system/export-logs")
    assert resp.status_code == 200
    bundle = Path(resp.json()["bundle"])
    assert bundle.exists() and bundle.suffix == ".zip" and bundle.stat().st_size > 0


def test_export_logs_carries_operator_note(client):
    import json
    import zipfile

    c, _ = client
    resp = c.post("/system/export-logs", json={"note": "OSI job failed on #REF!"})
    assert resp.status_code == 200
    with zipfile.ZipFile(Path(resp.json()["bundle"])) as zf:
        meta = json.loads(zf.read("metadata.json"))
    assert meta["note"] == "OSI job failed on #REF!"


def test_status_reports_service_account(client):
    c, _ = client
    status = c.get("/system/status").json()
    assert "service_account" in status
    assert isinstance(status["service_account_is_system"], bool)


def test_email_preview(client):
    c, _ = client
    html = c.post("/email/preview", json={}).json()["html"]
    assert "<" in html and "ReportFlow" in html


def test_config_endpoint_has_no_secrets(client):
    c, _ = client
    cfg = c.get("/config").json()
    assert "smtp" in cfg
    assert "password" not in str(cfg).lower()


def test_smtp_test_success_against_local_server(client):
    import socket

    from aiosmtpd.controller import Controller

    class _Ok:
        async def handle_DATA(self, server, session, envelope):
            return "250 OK"

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    controller = Controller(_Ok(), hostname="127.0.0.1", port=port)
    controller.start()
    try:
        c, _ = client
        resp = c.post(
            "/system/smtp-test",
            json={"host": "127.0.0.1", "port": port, "use_starttls": False, "username": ""},
        )
        assert resp.status_code == 200 and resp.json()["ok"] is True
    finally:
        controller.stop()


def test_smtp_test_failure_reports_reason(client):
    c, _ = client
    resp = c.post(
        "/system/smtp-test",
        json={"host": "127.0.0.1", "port": 1, "use_starttls": False, "username": ""},
    )
    assert resp.status_code == 400
    assert "could not connect" in resp.json()["detail"]


def test_smtp_test_username_without_password_skips_login(client):
    """Anonymous relays (port 25) must be testable even when a username is filled in
    but no password exists — login is simply skipped."""
    import socket

    from aiosmtpd.controller import Controller

    class _Ok:
        async def handle_DATA(self, server, session, envelope):
            return "250 OK"

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    controller = Controller(_Ok(), hostname="127.0.0.1", port=port)
    controller.start()
    try:
        c, _ = client
        resp = c.post(
            "/system/smtp-test",
            json={
                "host": "127.0.0.1",
                "port": port,
                "use_starttls": False,
                "username": "no-reply@corp.example.com",  # set, but no password anywhere
            },
        )
        assert resp.status_code == 200 and resp.json()["ok"] is True
    finally:
        controller.stop()


def test_smtp_test_requires_host(client):
    c, _ = client
    resp = c.post("/system/smtp-test", json={"host": "", "username": ""})
    assert resp.status_code == 400
    assert "host" in resp.json()["detail"].lower()


def test_settings_update_persists(client):
    c, _ = client
    resp = c.put(
        "/settings",
        json={
            "smtp": {"host": "smtp.new.example.com", "port": 2525, "use_starttls": False},
            "test": {"developer_bundle_recipients": ["new-dev@corp.example.com"]},
        },
    )
    assert resp.status_code == 200
    cfg = c.get("/config").json()
    assert cfg["smtp"]["host"] == "smtp.new.example.com"
    assert cfg["smtp"]["port"] == 2525
    assert cfg["test"]["developer_bundle_recipients"] == ["new-dev@corp.example.com"]


def test_the_removed_global_test_fallback_is_ignored_not_rejected(client):
    """Settings saved or exported before 0.14 still carry test.recipients; they load."""
    c, _ = client
    resp = c.put("/settings", json={"test": {"recipients": ["old@corp.example.com"]}})
    assert resp.status_code == 200
    assert "recipients" not in c.get("/config").json()["test"]


def test_settings_rejects_invalid(client):
    c, _ = client
    assert c.put("/settings", json={}).status_code == 400
    assert c.put("/settings", json={"smtp": {"port": -5}}).status_code == 400


def test_smtp_password_lifecycle(client):
    c, _ = client
    assert c.get("/system/smtp-password").json() == {"set": False}
    assert c.post("/system/smtp-password", json={"password": "hunter2"}).status_code == 200
    assert c.get("/system/smtp-password").json() == {"set": True}
    assert c.delete("/system/smtp-password").status_code == 200
    assert c.get("/system/smtp-password").json() == {"set": False}


def test_system_logs_endpoint(client):
    c, _ = client
    resp = c.get("/system/logs", params={"process": "service", "tail": 100})
    assert resp.status_code == 200
    assert "log" in resp.json()
    assert c.get("/system/logs", params={"process": "bogus"}).status_code == 400


def test_email_template_get_put(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))

    assert c.get("/jobs/daily/email-template").json()["exists"] is False

    html = "<p>Hello {{ job_name }}</p>"
    resp = c.put("/jobs/daily/email-template", json={"content": html})
    assert resp.status_code == 200
    saved_path = Path(resp.json()["path"])
    assert saved_path.exists()
    assert saved_path.read_text(encoding="utf-8") == html

    got = c.get("/jobs/daily/email-template").json()
    assert got["content"] == html and got["exists"] is True
    assert got["linked"] is False  # its own per-job file, not a linked one
    # the job now points at the per-job template file
    assert c.get("/jobs/daily").json()["job"]["email_template_path"] == str(saved_path)


def test_multiple_crons_register_multiple_triggers(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    payload = dict(_job_payload(tmp_path), schedule_crons=["0 6 * * *", "0 18 * * *"])
    assert c.post("/jobs", json=payload).status_code == 201

    scheduled = c.get("/system/status").json()["scheduled_jobs"]
    assert sorted(scheduled) == ["daily#0", "daily#1"]


def test_rename_job_moves_history_and_template(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))
    c.put("/jobs/daily/email-template", json={"content": "<p>{{ job_name }}</p>"})
    run_id = c.post("/jobs/daily/dry-run").json()["run_id"]
    assert _wait_done(c, run_id) == "success"
    launcher = c.app.state.svc.launcher
    for _ in range(50):  # the run thread lets go of the job just after the final status
        if not launcher.inflight_job_names():
            break
        time.sleep(0.1)

    job = c.get("/jobs/daily").json()["job"]
    resp = c.put("/jobs/daily", json=dict(job, name="Daily Sales"))
    assert resp.status_code == 200 and resp.json()["renamed_from"] == "daily"

    assert c.get("/jobs/daily").status_code == 404
    renamed = c.get("/jobs/Daily Sales").json()["job"]
    assert renamed["email_template_path"].endswith("Daily Sales.html")
    assert c.get("/jobs/Daily Sales/email-template").json()["content"] == "<p>{{ job_name }}</p>"
    old_tpl = Path(job["email_template_path"])
    assert not old_tpl.exists()  # moved, not duplicated
    assert [r["run_id"] for r in c.get("/runs", params={"job": "Daily Sales"}).json()] == [run_id]
    assert c.get("/runs", params={"job": "daily"}).json() == []


def test_rename_refuses_existing_name_and_running_job(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))
    c.post("/jobs", json=dict(_job_payload(tmp_path), name="weekly"))
    job = c.get("/jobs/daily").json()["job"]

    resp = c.put("/jobs/daily", json=dict(job, name="WEEKLY"))
    assert resp.status_code == 409 and "already exists" in resp.json()["detail"]

    launcher = c.app.state.svc.launcher
    with queued_run(launcher, "daily"):  # a run queued or in flight
        resp = c.put("/jobs/daily", json=dict(job, name="renamed"))
        assert resp.status_code == 409 and "running" in resp.json()["detail"]
    assert c.get("/jobs/daily").status_code == 200  # nothing changed


def test_rename_only_letter_case(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))
    c.put("/jobs/daily/email-template", json={"content": "<p>x</p>"})
    job = c.get("/jobs/daily").json()["job"]

    assert c.put("/jobs/daily", json=dict(job, name="Daily")).status_code == 200
    names = [j["name"] for j in c.get("/jobs").json()]
    assert names == ["Daily"]
    assert c.get("/jobs/Daily/email-template").json()["content"] == "<p>x</p>"


def test_template_check_and_linked_flag(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    good = tmp_path / "mine.html"
    good.write_text("<p>{{ today }}</p>", encoding="utf-8")
    broken = tmp_path / "broken.html"
    broken.write_text("<p>{{ today </p>", encoding="utf-8")

    assert c.post("/email/template-check", json={"path": str(good)}).json() == {"ok": True}
    missing = c.post("/email/template-check", json={"path": str(tmp_path / "nope.html")})
    assert missing.status_code == 400 and "cannot read" in missing.json()["detail"]
    bad = c.post("/email/template-check", json={"path": str(broken)})
    assert bad.status_code == 400 and "does not render" in bad.json()["detail"]

    payload = dict(_job_payload(tmp_path), email_template_path=str(good))
    c.post("/jobs", json=payload)
    got = c.get("/jobs/daily/email-template").json()
    assert got["linked"] is True and got["path"] == str(good)
    assert got["content"] == "<p>{{ today }}</p>"

    c.put("/jobs/daily/email-template", json={"content": "<p>own</p>"})  # back to its own copy
    assert c.get("/jobs/daily/email-template").json()["linked"] is False


def test_pi_trust_endpoints(client, monkeypatch):
    from reportflow.core import vsto_trust

    c, _ = client
    state = {"trusted": False}
    addin = {"name": "PI DataLink", "label": "PI DataLink (64-bit Excel)", "manifest": "C:/PI.vsto"}
    monkeypatch.setattr(
        vsto_trust, "trust_status", lambda: [{**addin, "trusted": state["trusted"]}]
    )

    def trust():
        state["trusted"] = True
        return [{**addin, "result": "trusted"}]

    monkeypatch.setattr(vsto_trust, "trust_pi_addins", trust)
    # Excel had also switched PI DataLink off (its Disabled Items list), as in the field.
    from reportflow.core import excel_disabled

    off = ["PI DataLink"]
    monkeypatch.setattr(excel_disabled, "disabled_pi_addins", lambda: list(off))

    def reenable():
        names = list(off)
        off.clear()
        return names, []

    monkeypatch.setattr(excel_disabled, "reenable_pi_addins", reenable)
    status = c.get("/system/pi-trust").json()
    assert status["account"] and status["addins"][0]["trusted"] is False
    assert status["addins"][0]["disabled"] is True and status["disabled"] == ["PI DataLink"]
    applied = c.post("/system/pi-trust").json()
    assert applied["results"][0]["result"] == "trusted"
    assert applied["reenabled"] == ["PI DataLink"] and applied["reenable_failed"] == []
    after = c.get("/system/pi-trust").json()
    assert after["addins"][0]["trusted"] is True
    assert after["addins"][0]["disabled"] is False and after["disabled"] == []


def test_email_groups_rename_follows_into_jobs_and_in_use_groups_stay(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    groups = [
        {"name": "Plant leads", "members": ["a@corp.example.com", "b@corp.example.com"]},
        {"name": "Spare", "members": ["s@corp.example.com"]},
    ]
    assert c.put("/email-groups", json={"groups": groups}).status_code == 200
    job = dict(_job_payload(tmp_path))
    job["prod"] = {
        "to": ["boss@corp.example.com"],
        "cc": ["x@corp.example.com", {"group": "Plant leads"}, "y@corp.example.com"],
    }
    assert c.post("/jobs", json=job).status_code == 201

    # The promotion confirmation names everyone production will get, groups expanded.
    summary = next(j for j in c.get("/jobs").json() if j["name"] == "daily")
    assert summary["prod_recipients"] == [
        "boss@corp.example.com",
        "x@corp.example.com",
        "a@corp.example.com",
        "b@corp.example.com",
        "y@corp.example.com",
    ]

    # Deleting a group a job still uses is refused, naming the job.
    resp = c.put("/email-groups", json={"groups": [groups[1]]})
    assert resp.status_code == 409 and "daily" in resp.json()["detail"]

    # Renaming carries the job along; the unused group can go.
    renamed = {**groups[0], "name": "Plant managers", "renamed_from": "Plant leads"}
    assert c.put("/email-groups", json={"groups": [renamed]}).status_code == 200
    # ... and the renamed group keeps its place in the list.
    assert c.get("/jobs/daily").json()["job"]["prod"]["cc"] == [
        "x@corp.example.com",
        {"group": "Plant managers"},
        "y@corp.example.com",
    ]
    names = [g["name"] for g in c.get("/config").json()["email"]["groups"]]
    assert names == ["Plant managers"]


def test_dashboard_order_is_saved_and_must_name_every_job(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    for name in ("alpha", "beta", "gamma"):
        assert c.post("/jobs", json={**_job_payload(tmp_path), "name": name}).status_code == 201
    assert c.post("/jobs/reorder", json={"names": ["GAMMA", "alpha", "beta"]}).json()["ok"]
    assert [j["name"] for j in c.get("/jobs").json()] == ["gamma", "alpha", "beta"]
    # A job added or removed meanwhile (another window): refused, nothing changes.
    for names in (["gamma", "alpha"], ["gamma", "alpha", "beta", "delta"], ["a", "a", "b"]):
        assert c.post("/jobs/reorder", json={"names": names}).status_code == 409
    assert [j["name"] for j in c.get("/jobs").json()] == ["gamma", "alpha", "beta"]


def _three_jobs_each_with_a_run(client, warnings: dict[str, str]) -> None:
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    for name in ("alpha", "beta", "gamma"):
        assert c.post("/jobs", json={**_job_payload(tmp_path), "name": name}).status_code == 201
        c.app.state.svc.run_store.upsert(
            RunRecord(
                run_id=f"run-{name}",
                job_name=name,
                trigger=RunTrigger.SCHEDULED,
                status=RunStatus.SUCCESS,
                started_at="2026-12-22T06:00:00",
                finished_at="2026-12-22T06:01:00",
                warnings=[warnings[name]] if name in warnings else [],
            )
        )


def test_a_sheet_name_with_braces_does_not_empty_the_dashboard(client):
    """0.17.0: one run with error cells on a sheet called "Unit {A}" made GET /jobs fail —
    no job card at all — and the job could not be opened either."""
    c, _ = client
    odd = "sheet 'Unit {A}': 3 error cell(s) (#REF!) — delivered anyway"
    _three_jobs_each_with_a_run(client, {"beta": odd})
    jobs = {j["name"]: j for j in c.get("/jobs").json()}
    assert list(jobs) == ["alpha", "beta", "gamma"]
    assert jobs["beta"]["last_headline"] == "Built, with 1 thing to check."
    assert c.get("/jobs/beta").json()["summary"]["last_headline"] == jobs["beta"]["last_headline"]


def test_one_odd_run_never_takes_the_other_jobs_with_it(client, monkeypatch):
    from reportflow.core import explain

    c, _ = client
    _three_jobs_each_with_a_run(client, {"beta": "sheet 'X': odd\nmore"})
    plain_words = explain.run

    def trip_over_beta(run):
        if run.job_name == "beta":
            raise KeyError("A")
        return plain_words(run)

    monkeypatch.setattr(explain, "run", trip_over_beta)
    jobs = {j["name"]: j for j in c.get("/jobs").json()}
    assert jobs["beta"]["last_headline"] == "sheet 'X': odd"  # its own first line
    assert jobs["alpha"]["last_headline"] == jobs["gamma"]["last_headline"] == "Built."


def test_job_with_an_unknown_email_group_is_refused(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    job = dict(_job_payload(tmp_path))
    job["prod"] = {"to": [{"group": "Nobody"}]}
    resp = c.post("/jobs", json=job)
    assert resp.status_code == 400 and "doesn't exist" in resp.json()["detail"]


def test_send_test_email_validates_and_reports_plainly(client, monkeypatch):
    c, _ = client
    assert (
        c.post("/email/send-test", json={"to": "not-an-address", "template": "x"}).status_code
        == 422
    )
    sent = []
    monkeypatch.setattr(
        "reportflow.core.email.sender.send_template_test",
        lambda config, **kw: sent.append(kw),
    )
    resp = c.post(
        "/email/send-test",
        json={
            "to": "me@corp.example.com",
            "template": "<p>x</p>",
            "job_name": "daily",
            "stage": "live",
        },
    )
    assert resp.status_code == 200 and sent[0]["is_test"] is False
    assert sent[0]["to"] == "me@corp.example.com"

    def refuse(config, **kw):
        raise ValueError("The email server isn't set up yet — File → Settings → Email.")

    monkeypatch.setattr("reportflow.core.email.sender.send_template_test", refuse)
    resp = c.post("/email/send-test", json={"to": "me@corp.example.com", "template": "x"})
    assert resp.status_code == 400 and "isn't set up" in resp.json()["detail"]


# -- 0.16: stop a run, one run per job ------------------------------------------------


def _wait_for(predicate, timeout: float = 20.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


def test_stop_a_running_job_and_one_run_per_job(client, monkeypatch):
    c, tmp_path = client
    monkeypatch.setenv("REPORTFLOW_FAKE_MODE", "hang")
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))
    run_id = c.post("/jobs/daily/dry-run").json()["run_id"]
    # A second start, and a delete, are refused while it runs.
    busy = c.post("/jobs/daily/run")
    assert busy.status_code == 409 and "already" in busy.json()["detail"]
    assert c.delete("/jobs/daily").status_code == 409
    summary = next(j for j in c.get("/jobs").json() if j["name"] == "daily")
    assert summary["last_run_id"] == run_id and summary["active"]["run_id"] == run_id
    assert c.get(f"/runs/{run_id}").json()["live"]["phase"] in ("queued", "starting", "running")

    stop = c.post(f"/runs/{run_id}/stop", json={"by": r"CORP\tester"})
    assert stop.status_code == 202 and stop.json()["status"] == "stopping"
    done = _wait_for(
        lambda: (
            (r := c.get(f"/runs/{run_id}").json())["status"] != "running"
            and r["live"] is None
            and r
        )
    )
    assert done["status"] == "stopped" and r"Stopped by CORP\tester" in done["error_summary"]
    # Finished: a second stop is refused; an unknown run is 404.
    again = c.post(f"/runs/{run_id}/stop", json={"by": "x"})
    assert again.status_code == 409 and "already finished" in again.json()["detail"]
    assert c.post("/runs/nope/stop", json={"by": "x"}).status_code == 404


def test_a_running_row_with_nothing_behind_it_can_be_marked_stopped(client):
    from reportflow.core.state import RunRecord

    c, _ = client
    store = c.app.state.svc.run_store
    store.upsert(
        RunRecord(
            run_id="orphan",
            job_name="daily",
            trigger=RunTrigger.MANUAL,
            status=RunStatus.RUNNING,
            started_at="2026-11-24T11:54:30",
        )
    )
    resp = c.post("/runs/orphan/stop", json={"by": r"CORP\tester"})
    assert resp.status_code == 202 and resp.json()["status"] == "stopped"
    assert store.get("orphan").status is RunStatus.STOPPED


def test_a_scheduled_start_is_skipped_while_the_job_runs(client):
    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    c.post("/jobs", json=_job_payload(tmp_path))
    state = c.app.state.svc
    with queued_run(state.launcher, "daily"):
        before = len(state.run_store.list("daily"))
        state.scheduler._fire("daily")
        assert len(state.run_store.list("daily")) == before  # no second run recorded


def test_nightly_maintenance_deletes_old_reports_of_jobs_that_ask(client):
    from datetime import datetime, timedelta

    from reportflow.core.report_cleanup import record_run_files

    c, tmp_path = client
    _make_wb(tmp_path / "t.xlsx")
    asks = {**_job_payload(tmp_path), "delete_reports_after_days": 7}
    assert c.post("/jobs", json=asks).status_code in (200, 201)
    quiet = {**_job_payload(tmp_path), "name": "weekly", "output_name": "w_{run_id}"}
    assert c.post("/jobs", json=quiet).status_code in (200, 201)
    state = c.app.state.svc
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    long_ago = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    yesterday = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
    files = {}
    for job, run_id, when in (
        ("daily", "d1", long_ago),
        ("daily", "d2", yesterday),
        ("weekly", "w1", long_ago),
        ("weekly", "w2", yesterday),
    ):
        files[run_id] = out / f"{run_id}.xlsx"
        files[run_id].write_bytes(b"PK")
        record_run_files(
            state.run_store,
            job_name=job,
            run_id=run_id,
            finished_at=when,
            ok=True,
            files=[files[run_id]],
        )
    state.run_maintenance()
    assert not files["d1"].exists()  # 'daily' asked for 7 days
    assert files["d2"].exists() and files["w1"].exists() and files["w2"].exists()


# -- a settings file that can't be read (0.17.1) -------------------------------------------------

_JOBS = ["Boiler report", "Daily sales"]


def _named_job(name: str) -> dict:
    return {
        "name": name,
        "input_excel_path": r"C:\Reports\in.xlsx",
        "sheet_names": ["Summary"],
        "schedule_crons": ["0 6 * * *"],
        "prod": {"to": ["boss@corp.example.com"]},
        "test": {"to": ["dev@corp.example.com"]},
    }


def _settings_file() -> tuple[Path, bytes]:
    """reportflow.toml with two scheduled jobs, as ReportFlow writes it."""
    path = save_config(
        AppConfig(
            app=AppSettings(log_retention_days=365),
            smtp=SmtpConfig(host="smtp.corp.example.com"),
            job=[_named_job(name) for name in _JOBS],
        )
    )
    return path, path.read_bytes()


def _start(path: Path, content: bytes) -> TestClient:
    path.write_bytes(content)
    return TestClient(create_app(ServiceState(worker_command=[sys.executable, FAKE])))


def _copies(path: Path) -> list[Path]:
    return sorted(path.parent.glob("reportflow.toml.invalid-*"))


@pytest.fixture
def damaged():
    """A service started on a settings file with a typical slip in it — a path typed with
    single backslashes: (client, the file, its right content)."""
    path, good = _settings_file()
    with _start(path, good.replace(rb"C:\\Reports", rb"C:\Reports")) as c:
        yield c, path, good


def test_an_unreadable_settings_file_is_explained_and_kept(damaged):
    c, path, good = damaged
    status = c.get("/system/status").json()
    assert "reportflow.toml" in status["config_error"]
    problem = status["config_problem"]
    line = good[: good.index(b"C:")].count(b"\n") + 1
    assert problem["reason"].startswith(f"There is a mistake on line {line}: in a path, write")
    assert problem["file"] == str(path) and problem["locked"] is False
    assert problem["copy"] == str(_copies(path)[0])
    assert _copies(path)[0].read_bytes() == path.read_bytes() != good
    assert status["job_count"] == 0 and c.get("/jobs").json() == []


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("PUT", "/settings", {"smtp": {"host": "smtp.corp.example.com"}}),
        ("PUT", "/email-groups", {"groups": []}),
        ("POST", "/jobs", _named_job("New")),
        ("POST", "/jobs/reorder", {"names": []}),
        ("PUT", "/jobs/Daily sales", _named_job("Daily sales")),
        ("PUT", "/jobs/Daily sales", _named_job("Renamed")),
        ("DELETE", "/jobs/Daily sales", None),
        ("POST", "/jobs/Daily sales/stage", {"stage": "live"}),
        ("PUT", "/jobs/Daily sales/email-template", {"content": "Hello"}),
        ("POST", "/jobs/Daily sales/run", None),
        ("POST", "/jobs/Daily sales/dry-run", None),
        ("GET", "/jobs/Daily sales", None),
        # "The email server isn't set up yet — File → Settings → Email", they said.
        ("POST", "/email/send-test", {"to": "me@corp.example.com", "template": "x"}),
        ("POST", "/system/send-dev-logs", {"note": ""}),
    ],
)
def test_nothing_is_saved_over_an_unreadable_settings_file(damaged, method, url, body):
    """The app's own advice — re-save from Settings — wiped every job until 0.17.1."""
    c, path, _good = damaged
    before = path.read_bytes()
    resp = c.request(method, url, json=body)
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "can't read its settings file" in detail and "There is a mistake on line" in detail
    assert str(path) in detail and _copies(path)[0].name in detail
    assert path.read_bytes() == before


def test_a_repaired_settings_file_is_picked_up_with_its_jobs(damaged):
    c, path, good = damaged
    path.write_bytes(good)
    status = c.get("/system/status").json()
    assert status["config_error"] is None and status["config_problem"] is None
    assert status["job_count"] == 2
    assert sorted(status["scheduled_jobs"]) == ["Boiler report#0", "Daily sales#0"]
    assert [j["name"] for j in c.get("/jobs").json()] == _JOBS
    # From here on it saves as usual — on top of the jobs that are back.
    assert c.put("/settings", json={"smtp": {"host": "mail.corp.example.com"}}).status_code == 200
    saved = load_config()
    assert [j.name for j in saved.jobs] == _JOBS and saved.smtp.host == "mail.corp.example.com"
    assert len(_copies(path)) == 1


def test_looking_again_is_silent_until_the_file_changes(damaged, monkeypatch):
    c, path, good = damaged
    reads: list[int] = []
    lines: list[str] = []
    monkeypatch.setattr(app_module, "load_config", lambda: (reads.append(1), load_config())[1])
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="DEBUG")
    try:
        for _ in range(3):
            c.get("/system/status")
        assert not reads and not lines
        path.write_bytes(good + b"\n[smtp]\n")  # corrected, but now there is another mistake
        for _ in range(3):
            problem = c.get("/system/status").json()["config_problem"]
    finally:
        logger.remove(sink)
    assert "there twice" in problem["reason"]
    assert len(reads) == 1 and len(lines) == 1 and "still can't be read" in lines[0]
    assert len(_copies(path)) == 1  # the file as it was found; not one more for every attempt


def test_a_restart_with_the_same_damaged_file_keeps_one_copy(damaged):
    c, path, _good = damaged
    for _ in range(2):
        with _start(path, path.read_bytes()) as again:
            problem = again.get("/system/status").json()["config_problem"]
        assert problem["copy"] == str(_copies(path)[0]) and len(_copies(path)) == 1


def test_a_settings_file_still_being_written_is_not_taken(damaged, monkeypatch):
    """Its first half can be a valid file with fewer jobs — and would be saved like that."""
    c, path, good = damaged
    half = good[: good.rindex(b"[[job]]")]
    path.write_bytes(half)
    assert len(load_config().jobs) == 1
    with monkeypatch.context() as m:
        m.setattr(app_module, "time", SimpleNamespace(sleep=lambda _s: path.write_bytes(good)))
        first = c.get("/system/status").json()
    assert first["config_error"] is not None and first["job_count"] == 0
    assert c.get("/system/status").json()["job_count"] == 2


def test_a_save_that_meets_the_repair_keeps_every_job(damaged, monkeypatch):
    """The job list must not be read while it is empty: a moment later the file is in use, and
    saving "that list plus the new job" would wipe the jobs after all."""
    c, path, good = damaged
    svc = c.app.state.svc
    save_jobs = svc.save_jobs

    def repaired_just_now(jobs):
        path.write_bytes(good)
        svc.recheck_config()
        save_jobs(jobs)

    monkeypatch.setattr(svc, "save_jobs", repaired_just_now)
    assert c.post("/jobs", json=_named_job("New")).status_code == 409
    assert c.post("/jobs/reorder", json={"names": []}).status_code == 409
    path.write_bytes(good)
    assert c.post("/config/reload").json()["job_count"] == 2


def test_the_service_picks_a_repaired_file_up_with_no_app_open(damaged):
    c, path, good = damaged
    assert "config-watch" in [t.name for t in threading.enumerate()]
    waits = []

    class RepairedMeanwhile(threading.Event):
        def wait(self, timeout=None):
            waits.append(timeout)
            if len(waits) == 2:
                path.write_bytes(good)
            return False

    svc = c.app.state.svc
    svc.watch_config(RepairedMeanwhile())  # returns once the file could be read
    assert waits == [60, 60]
    assert svc.config_error is None and [j.name for j in svc.config.jobs] == _JOBS


@pytest.fixture
def restored():
    """A file of zeros, as a disk error leaves it, after its backup was copied back: Explorer keeps
    the backup's date, and both are equally long. (client, the file, its right content)"""
    path, good = _settings_file()
    written = path.stat().st_mtime_ns
    path.write_bytes(b"\0" * len(good))
    os.utime(path, ns=(written, written))
    with TestClient(create_app(ServiceState(worker_command=[sys.executable, FAKE]))) as c:
        assert "no text" in c.get("/system/status").json()["config_problem"]["reason"]
        path.write_bytes(good)
        os.utime(path, ns=(written, written))
        yield c, path, good


def test_a_restored_backup_is_picked_up_whatever_its_date_says(restored):
    c, _path, _good = restored

    class OneMinute(threading.Event):
        waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            return self.waits > 1

    svc = c.app.state.svc
    svc.watch_config(OneMinute())
    assert svc.config_error is None and [j.name for j in svc.config.jobs] == _JOBS


def test_start_empty_never_replaces_a_restored_backup(restored):
    c, path, good = restored
    refused = c.post("/config/start-empty")
    assert refused.status_code == 409 and "nothing was changed: 2 job(s)" in refused.text
    assert path.read_bytes() == good and len(_copies(path)) == 1
    assert c.get("/system/status").json()["job_count"] == 2


def test_start_empty_leaves_a_file_alone_that_is_being_saved(damaged, monkeypatch):
    """An editor can write twice. The right file was in place, and an empty one replaced it."""
    c, path, good = damaged
    path.write_bytes(good + b"\n")
    with monkeypatch.context() as m:
        m.setattr(app_module, "time", SimpleNamespace(sleep=lambda _s: path.write_bytes(good)))
        refused = c.post("/config/start-empty")
    assert refused.status_code == 409 and "left it as it is" in refused.json()["detail"]
    assert path.read_bytes() == good
    assert c.get("/system/status").json()["job_count"] == 2


def test_another_port_in_the_repaired_file_asks_for_one_restart(monkeypatch):
    """Started on a damaged file the service listens on the standard port. The app looks for it
    on the port in the file the next time it is opened, and then only said "Disconnected"."""
    from reportflow.service import __main__ as service_main

    started: list = []
    monkeypatch.setattr(service_main, "configure_logging", lambda _name: None)
    monkeypatch.setattr(service_main, "take_instance_lock", lambda: True)
    monkeypatch.setattr(ServiceState, "_apply_log_level", lambda _self: None)  # keeps the sink
    monkeypatch.setattr(service_main.uvicorn, "run", lambda app, **kw: started.append((app, kw)))
    path = save_config(AppConfig(app=AppSettings(api_port=9123), job=[_named_job("Daily sales")]))
    good = path.read_bytes()

    assert service_main.main([]) == 0
    assert started[0][0].state.svc.restart_needed() is None  # it listens where the file says

    path.write_bytes(good.replace(rb"C:\\Reports", rb"C:\Reports"))
    assert service_main.main([]) == 0
    app, listening = started[1]
    assert listening["port"] == 8787
    with TestClient(app) as c:
        assert c.get("/system/status").json()["restart_needed"] is None  # first things first
        lines: list[str] = []
        sink = logger.add(lambda m: lines.append(m.record["message"]), level="WARNING")
        path.write_bytes(good)
        for _ in range(2):
            status = c.get("/system/status").json()
        logger.remove(sink)
    said = "The settings file names another port (9123). Restart the ReportFlow service once."
    assert status["job_count"] == 1 and status["restart_needed"] == said
    assert lines == [said]


def test_the_watch_ends_with_the_service_and_is_not_needed_for_a_good_file():
    path, good = _settings_file()

    def watching() -> list[threading.Thread]:
        return [t for t in threading.enumerate() if t.name == "config-watch"]

    with _start(path, b"broken"):
        (thread,) = watching()
    thread.join(5)
    assert not thread.is_alive()
    with _start(path, good):
        assert not watching()


def test_a_locked_settings_file_is_read_as_soon_as_it_is_free():
    import win32con
    import win32file

    path, _good = _settings_file()
    lock = win32file.CreateFile(  # no sharing, as a backup or a virus scanner can open it
        str(path), win32con.GENERIC_READ, 0, None, win32con.OPEN_EXISTING, 0, None
    )
    try:
        with TestClient(create_app(ServiceState(worker_command=[sys.executable, FAKE]))) as c:
            for _ in range(2):
                problem = c.get("/system/status").json()["config_problem"]
                assert problem["locked"] is True and problem["copy"] is None
                assert problem["reason"].startswith("Another program has the file open")
            refused = c.post("/config/start-empty")
            assert refused.status_code == 409 and "nothing was changed" in refused.json()["detail"]
            lock.Close()
            assert c.get("/system/status").json()["job_count"] == 2
    finally:
        lock.Close()
    assert not _copies(path)  # nothing was wrong with it


def test_history_outlives_an_unreadable_settings_file(damaged):
    """Its retention setting (365 days here) is unknown then: 30 days, the default, deleted
    most of the history — for good."""
    c, path, good = damaged
    svc = c.app.state.svc
    started = datetime.now() - timedelta(days=100)
    run_dir = paths.runs_dir() / "old-run"
    run_dir.mkdir()
    os.utime(run_dir, (started.timestamp(),) * 2)
    svc.run_store.upsert(
        RunRecord(
            run_id="old-run",
            job_name=_JOBS[0],
            trigger=RunTrigger.SCHEDULED,
            status=RunStatus.SUCCESS,
            started_at=started.isoformat(timespec="seconds"),
        )
    )
    svc.run_maintenance()
    assert run_dir.is_dir() and svc.run_store.get("old-run") is not None
    path.write_bytes(good)
    svc.recheck_config()
    svc.run_maintenance()  # with the real setting
    assert run_dir.is_dir() and svc.run_store.get("old-run") is not None


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("\ufeff{}".encode("utf-16"), "isn't saved as UTF-8"),
        ("{}\n# été".encode("cp1252"), "isn't saved as UTF-8"),
        (b"", "There is no text in the file"),
        (b"\0" * 4096, "There is no text in the file"),
        (b"[app]\nteams = true\n", "“teams” in [app]. Check its spelling. If a newer version"),
        (b"[[job]]\nname = 5\nprod = 7\n", "in job “5”"),
    ],
    ids=["utf-16", "ansi", "empty", "zeros", "newer version", "wrong kind"],
)
def test_whatever_the_file_holds_the_service_starts_and_says_why(content, reason):
    path, _good = _settings_file()
    with _start(path, content) as c:
        assert reason in c.get("/system/status").json()["config_problem"]["reason"]
        assert c.put("/settings", json={"smtp": {"host": "x"}}).status_code == 409
    assert path.read_bytes() == content


def test_start_with_empty_settings_keeps_the_file_as_it_is_now(damaged):
    c, path, good = damaged
    tried = good.replace(b'"Daily sales"', b'"Daily sales')  # a repair that didn't work out
    path.write_bytes(tried)
    answer = c.post("/config/start-empty").json()
    assert answer["ok"] and Path(answer["copy"]).read_bytes() == tried
    assert len(_copies(path)) == 2  # and the file as it was found
    status = c.get("/system/status").json()
    assert status["config_error"] is None and status["job_count"] == 0
    assert c.post("/jobs", json=_named_job("New")).status_code == 201
    with _start(path, path.read_bytes()) as again:  # also after a restart
        assert again.get("/system/status").json()["job_count"] == 1


def test_start_with_empty_settings_keeps_the_history(damaged):
    """How long to keep it was a setting in the old file (365 days here). With the standard 30
    the next night deleted the rest for good — also for somebody who repairs the copy later."""
    c, _path, _good = damaged
    svc = c.app.state.svc
    started = datetime.now() - timedelta(days=300)
    svc.run_store.upsert(
        RunRecord(
            run_id="old-run",
            job_name=_JOBS[0],
            trigger=RunTrigger.SCHEDULED,
            status=RunStatus.SUCCESS,
            started_at=started.isoformat(timespec="seconds"),
        )
    )
    assert c.post("/config/start-empty").status_code == 200
    svc.run_maintenance()
    assert svc.run_store.get("old-run") is not None
    assert load_config().app.log_retention_days == 365


def test_start_empty_changes_nothing_when_the_file_can_be_read(damaged):
    c, path, good = damaged
    path.write_bytes(good)  # repaired while the question was on the screen
    for _ in range(2):
        refused = c.post("/config/start-empty")
        assert refused.status_code == 409 and "nothing was changed: 2 job(s)" in refused.text
        assert path.read_bytes() == good
    assert c.get("/system/status").json()["job_count"] == 2


def test_without_a_copy_there_are_no_empty_settings(damaged, monkeypatch):
    c, path, good = damaged
    tried = good + b"\nbroken again"
    path.write_bytes(tried)
    write_bytes = Path.write_bytes

    def disk_full(self, data):
        if ".invalid-" in self.name:
            write_bytes(self, data[:10])
            raise OSError(28, "No space left on device")
        return write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", disk_full)
    refused = c.post("/config/start-empty")
    assert refused.status_code == 409 and "couldn't be copied" in refused.json()["detail"]
    assert path.read_bytes() == tried and len(_copies(path)) == 1  # no half copy either
    assert c.get("/system/status").json()["config_problem"] is not None
