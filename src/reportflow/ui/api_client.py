"""Thin HTTP client for the local ReportFlow Service API."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx
from loguru import logger


class ApiError(Exception):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def default_base_url() -> str:
    """Read the API base URL from local config, falling back to the default."""
    try:
        from reportflow.core.config.loader import load_config

        return load_config().ui.api_base_url
    except Exception:  # noqa: BLE001 — config may be missing/unreadable from the UI
        return "http://127.0.0.1:8787"


def _job_path(name: str, tail: str = "") -> str:
    """``/jobs/<name><tail>`` with the whole name quoted. Raw, a ``#`` cut the URL short and
    ``%41`` became ``A``, so Delete on "Boiler#2" deleted the job "Boiler". The dots too:
    httpx drops a path part that is just ``.`` or ``..``."""
    return f"/jobs/{quote(name, safe='').replace('.', '%2E')}{tail}"


class ApiClient:
    def __init__(self, base_url: str | None = None, *, timeout: float = 30.0) -> None:
        self.base_url = (base_url or default_base_url()).rstrip("/")
        # trust_env=False: NEVER route localhost API calls through HTTP(S)_PROXY /
        # corporate proxies — browsers bypass proxies for localhost but httpx does not,
        # which made the UI get proxy 403s while the service was perfectly reachable.
        self._client = httpx.Client(timeout=timeout, trust_env=False)

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, path: str, *, quiet: bool = False, **kw: Any) -> Any:
        """``quiet``: the caller expects the service may be down (e.g. while it restarts),
        so an unreachable service is logged at DEBUG, not as a warning."""
        try:
            resp = self._client.request(method, f"{self.base_url}{path}", **kw)
        except httpx.HTTPError as e:
            (logger.debug if quiet else logger.warning)(
                "API {} {} unreachable: {}", method, path, e
            )
            raise ApiError(f"service not reachable at {self.base_url}: {e}") from e
        if resp.status_code >= 400:
            detail = _safe_detail(resp)
            logger.warning("API {} {} -> {}: {}", method, path, resp.status_code, detail)
            raise ApiError(detail, resp.status_code)
        logger.debug("API {} {} -> {}", method, path, resp.status_code)
        if resp.headers.get("content-type", "").startswith("application/json"):
            return resp.json()
        return resp.text

    # -- system --
    def health(self) -> dict:
        return self._request("GET", "/health")

    def system_status(self, *, quiet: bool = False) -> dict:
        return self._request("GET", "/system/status", quiet=quiet)

    def get_config(self) -> dict:
        return self._request("GET", "/config")

    def start_with_empty_settings(self) -> dict:
        """Replace a settings file the service can't read by an empty one; ``copy`` in the
        answer is where the old one is kept (ApiError 409: nothing was changed)."""
        return self._request("POST", "/config/start-empty")

    def send_dev_logs(self, note: str = "") -> dict:
        return self._request("POST", "/system/send-dev-logs", json={"note": note})

    def export_logs(self, note: str = "") -> dict:
        return self._request("POST", "/system/export-logs", json={"note": note})

    def purge_logs(self, older_than_days: int | None = None, *, everything: bool = False) -> dict:
        payload: dict[str, Any] = {"all": everything}
        if older_than_days is not None:
            payload["older_than_days"] = older_than_days
        return self._request("POST", "/system/purge-logs", json=payload)

    def get_service_account(self) -> dict:
        return self._request("GET", "/system/service-account")

    def set_service_account(self, user: str, password: str) -> dict:
        return self._request(
            "POST", "/system/service-account", json={"user": user, "password": password}
        )

    def put_email_groups(self, groups: list[dict]) -> dict:
        """Replace Settings → Email groups (``renamed_from`` carries jobs to a new name)."""
        return self._request("PUT", "/email-groups", json={"groups": groups})

    def pi_trust_status(self) -> dict:
        return self._request("GET", "/system/pi-trust")

    def fix_pi_datalink(self) -> dict:
        """Trust the PI add-ins and take them off Excel's Disabled Items list."""
        return self._request("POST", "/system/pi-trust")

    # -- jobs --
    def list_jobs(self) -> list[dict]:
        return self._request("GET", "/jobs")

    def get_job(self, name: str) -> dict:
        return self._request("GET", _job_path(name))

    def create_job(self, job: dict) -> dict:
        return self._request("POST", "/jobs", json=job)

    def update_job(self, name: str, job: dict) -> dict:
        return self._request("PUT", _job_path(name), json=job)

    def delete_job(self, name: str) -> dict:
        return self._request("DELETE", _job_path(name))

    def reorder_jobs(self, names: list[str]) -> dict:
        """Save the dashboard's order; ``names`` must name every job once (else 409)."""
        return self._request("POST", "/jobs/reorder", json={"names": names})

    def run_job(self, name: str) -> dict:
        return self._request("POST", _job_path(name, "/run"))

    def dry_run_job(self, name: str) -> dict:
        return self._request("POST", _job_path(name, "/dry-run"))

    def set_job_stage(self, name: str, stage: str) -> dict:
        return self._request("POST", _job_path(name, "/stage"), json={"stage": stage})

    # -- runs --
    def list_runs(self, job: str | None = None, limit: int = 50) -> list[dict]:
        params: dict[str, Any] = {"limit": limit}
        if job:
            params["job"] = job
        return self._request("GET", "/runs", params=params)

    def get_run(self, run_id: str) -> dict:
        return self._request("GET", f"/runs/{run_id}")

    def stop_run(self, run_id: str) -> dict:
        """Stop a waiting or running run (its Excel is closed; nothing is emailed)."""
        user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".strip("\\")
        return self._request("POST", f"/runs/{run_id}/stop", json={"by": user or "someone"})

    def get_run_log(self, run_id: str) -> dict:
        return self._request("GET", f"/runs/{run_id}/log")

    # -- workbook / email --
    def workbook_sheets(self, path: str) -> list[str]:
        return self._request("POST", "/workbook/sheets", json={"path": path})["sheets"]

    def sheet_reader(self) -> Callable[[str], list[str]]:
        """A sheet-name reader safe to call on a worker thread: each call uses its own
        short-lived client, so no HTTP connection is shared between threads."""
        base_url = self.base_url

        def read(path: str) -> list[str]:
            client = ApiClient(base_url, timeout=20.0)
            try:
                return client.workbook_sheets(path)
            finally:
                client.close()

        return read

    def email_preview(self, job_name: str | None = None) -> str:
        payload = {"job_name": job_name} if job_name else {}
        return self._request("POST", "/email/preview", json=payload)["html"]

    def send_test_email(self, payload: dict) -> dict:
        """Email one sample of a job's message (``POST /email/send-test``)."""
        return self._request("POST", "/email/send-test", json=payload)

    def test_email_sender(self) -> Callable[[dict], dict]:
        """``send_test_email`` safe to call on a worker thread: its own short-lived client."""
        base_url = self.base_url

        def send(payload: dict) -> dict:
            client = ApiClient(base_url, timeout=60.0)
            try:
                return client.send_test_email(payload)
            finally:
                client.close()

        return send

    def get_email_template(self, job_name: str) -> dict:
        return self._request("GET", _job_path(job_name, "/email-template"))

    def check_email_template(self, path: str) -> dict:
        """Ask the service whether it can read + render a template file (ApiError if not)."""
        return self._request("POST", "/email/template-check", json={"path": path})

    def put_email_template(self, job_name: str, content: str) -> dict:
        return self._request(
            "PUT", _job_path(job_name, "/email-template"), json={"content": content}
        )

    # -- settings / secrets / logs --
    def update_settings(self, sections: dict) -> dict:
        return self._request("PUT", "/settings", json=sections)

    def smtp_password_status(self) -> bool:
        return bool(self._request("GET", "/system/smtp-password")["set"])

    def set_smtp_password(self, password: str) -> dict:
        return self._request("POST", "/system/smtp-password", json={"password": password})

    def clear_smtp_password(self) -> dict:
        return self._request("DELETE", "/system/smtp-password")

    def smtp_test(self, smtp: dict) -> dict:
        return self._request("POST", "/system/smtp-test", json=smtp)

    def system_logs(self, process: str = "service", tail: int = 500) -> str:
        return self._request("GET", "/system/logs", params={"process": process, "tail": tail})[
            "log"
        ]


def _safe_detail(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict) and "detail" in data:
            return str(data["detail"])
    except Exception:  # noqa: BLE001
        pass
    return f"HTTP {resp.status_code}"
