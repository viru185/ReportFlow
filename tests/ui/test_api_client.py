"""Regressions of the local API client.

* It must ignore system proxy settings. Field bug: with HTTP_PROXY set (corporate machines),
  httpx routed 127.0.0.1 calls through the proxy, which rejected them with 403 while the
  service was perfectly reachable in a browser. The client is constructed with
  trust_env=False so localhost is never proxied.
* Every call about a job must reach THAT job, whatever is in its name (0.17.1): "Boiler#2"
  used to act on the job "Boiler".
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import uvicorn

from reportflow.core.config.models import JobConfig
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.state import RunRecord, RunTrigger
from reportflow.service.api import ServiceState, create_app
from reportflow.ui.api_client import ApiClient, ApiError


class _Health(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 — http.server API
        body = json.dumps({"status": "ok", "version": "test"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # silence
        pass


@pytest.fixture
def local_http_server():
    server = HTTPServer(("127.0.0.1", 0), _Health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


def test_client_ignores_proxy_env(local_http_server, monkeypatch):
    # A proxy address that is guaranteed dead: nothing listens on this port.
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead_port = s.getsockname()[1]
    s.close()
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(var, f"http://127.0.0.1:{dead_port}")

    client = ApiClient(local_http_server)
    try:
        # If the proxy env were honored, this would fail (dead proxy). It must succeed.
        assert client.health()["status"] == "ok"
    finally:
        client.close()


def test_unreachable_error_names_the_url():
    client = ApiClient("http://127.0.0.1:1", timeout=0.5)
    try:
        from reportflow.ui.api_client import ApiError

        with pytest.raises(ApiError, match=r"127\.0\.0\.1:1"):
            client.health()
    finally:
        client.close()


# -- job names in URLs -------------------------------------------------------------------------


@pytest.fixture
def live_service(monkeypatch):
    """The real service behind a real HTTP server. (Starlette's TestClient decodes a URL once
    more than uvicorn does, so it can't tell the job "A%41" from the job "AA".) Runs are only
    noted, not started."""
    state = ServiceState(worker_command=["unused"])
    started: list[tuple[str, str]] = []

    def submit(name: str, trigger: RunTrigger) -> str:
        started.append((name, trigger.value))
        return f"run-{len(started)}"

    monkeypatch.setattr(state.launcher, "submit_job_by_name", submit)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(state), log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    client = ApiClient(f"http://127.0.0.1:{listener.getsockname()[1]}")
    try:
        yield client, state, started
    finally:
        client.close()
        server.should_exit = True
        thread.join(timeout=20)
        listener.close()


def test_starting_with_empty_settings_is_refused_while_the_file_can_be_read(live_service):
    client, state, _started = live_service
    client.create_job(_job("Boiler"))
    with pytest.raises(ApiError, match="nothing was changed") as refused:
        client.start_with_empty_settings()
    assert refused.value.status_code == 409 and state.config.job("Boiler") is not None


def _job(name: str) -> dict:
    job = JobConfig.model_validate(
        {
            "name": name,
            "input_excel_path": "C:/Templates/report.xlsx",
            "sheet_names": ["Summary"],
            "prod": {"to": ["managers@corp.example.com"]},
            "test": {"to": ["dev@corp.example.com"]},
        }
    )
    return job.model_dump(mode="json")


# What the raw names used to turn into: these jobs must stay exactly as they are.
_NEIGHBOURS = ("Boiler", "AA", "Yield   test", "R")


@pytest.mark.parametrize(
    "name",
    [
        "Boiler#2",
        "#2 Boiler",
        "A%41",
        "Yield %20 test",
        "OEE 50% loss",
        "R&D; daily",
        "a+b = c, 100% (new) @ $5!",
        "Énergie – été",
        "日報",
        "Unit {A}'s [draft] ~1.5",
        ".",
        "..",
    ],
)
def test_every_job_call_reaches_the_job_it_names(live_service, name):
    api, state, started = live_service
    for job_name in (*_NEIGHBOURS, name):
        api.create_job(_job(job_name))
        state.run_store.upsert(
            RunRecord(
                run_id=f"id of {job_name}",
                job_name=job_name,
                trigger=RunTrigger.MANUAL,
                status=RunStatus.SUCCESS,
                started_at="2026-12-23T06:00:00",
            )
        )
    neighbours = [state.config.job(n) for n in _NEIGHBOURS]

    assert api.get_job(name)["job"]["name"] == name
    api.run_job(name)
    api.dry_run_job(name)
    assert started == [(name, "manual"), (name, "dry_run")]
    api.set_job_stage(name, "live")
    assert state.config.job(name).stage == "live"
    api.update_job(name, {**_job(name), "notes": "edited"})
    assert state.config.job(name).notes == "edited"
    api.put_email_template(name, "<p>only this job's</p>")
    assert api.get_email_template(name)["content"] == "<p>only this job's</p>"
    assert [r["run_id"] for r in api.list_runs(name)] == [f"id of {name}"]
    api.delete_job(name)
    assert state.config.job(name) is None

    assert [state.config.job(n) for n in _NEIGHBOURS] == neighbours


def test_a_missing_job_is_named_as_it_is(live_service):
    api, _state, _started = live_service
    api.create_job(_job("Boiler"))
    with pytest.raises(ApiError, match="unknown job: Boiler#2$") as refused:
        api.delete_job("Boiler#2")
    assert refused.value.status_code == 404
    assert [j["name"] for j in api.list_jobs()] == ["Boiler"]
