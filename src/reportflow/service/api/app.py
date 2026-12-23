"""FastAPI application wiring: state, lifespan, and all local-only endpoints."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from loguru import logger
from pydantic import BaseModel, EmailStr, Field

from reportflow import __version__
from reportflow.core import cron as cron_rules
from reportflow.core import explain, paths, secrets
from reportflow.core.config.loader import ConfigError, load_config, save_config
from reportflow.core.config.models import RECIPIENT_FIELDS, AppConfig, JobConfig
from reportflow.core.email import (
    build_log_bundle,
    redact_config,
    render_email,
    resolve_template,
    sample_context,
    send_dev_log_bundle,
)
from reportflow.core.email.recipients import resolve
from reportflow.core.ipc.contract import RunStatus
from reportflow.core.report_cleanup import delete_old_reports
from reportflow.core.secrets import SMTP_PASSWORD_KEY
from reportflow.core.state import RunStore, RunTrigger
from reportflow.service.bootstrap import seed_data_files
from reportflow.service.launcher import (
    JobBusyError,
    Launcher,
    ServiceClosingError,
    StopRefusedError,
)
from reportflow.service.scheduler import SchedulerService
from reportflow.service.workbook import WorkbookError, WorkbookNotFound, discover_sheets


class GroupInUseError(Exception):
    """Deleting these email groups would leave jobs pointing at nothing."""

    def __init__(self, in_use: dict[str, list[str]]) -> None:
        self.in_use = in_use
        detail = "; ".join(f"{name!r} (used by {', '.join(jobs)})" for name, jobs in in_use.items())
        super().__init__(
            f"Can't delete email group(s) still used by jobs: {detail}. "
            "Remove them from those jobs first."
        )


class ServiceState:
    """Holds the reloadable config plus the run store, launcher, and scheduler."""

    def __init__(self, worker_command: list[str] | None = None) -> None:
        seed_data_files()
        self.config_error: str | None = None
        self.config: AppConfig = self._load_or_default()
        self.run_store = RunStore()
        self.launcher = Launcher(self.run_store, lambda: self.config, worker_command=worker_command)
        self.scheduler = SchedulerService(self.launcher, maintenance=self.run_maintenance)
        self._lock = threading.Lock()

    def run_maintenance(self) -> None:
        """Purge run folders/bundles/rotated logs past the configured retention window."""
        from reportflow.core.maintenance import purge_logs

        try:
            purge_logs(
                self.config.app.log_retention_days,
                active_run_ids=set(self.launcher.inflight_run_ids()),  # waiting ones too
                run_store=self.run_store,
            )
        except Exception as e:  # noqa: BLE001 — housekeeping must never take the service down
            logger.error("Log maintenance failed: {}", e)
        # Jobs that opted in to "Delete this job's reports after N days" (also done after
        # each of their runs; this catches jobs that haven't run lately).
        for job in self.config.jobs:
            if not job.delete_reports_after_days:
                continue
            try:
                delete_old_reports(self.run_store, job.name, job.delete_reports_after_days)
            except Exception as e:  # noqa: BLE001
                logger.error("Deleting old reports of '{}' failed: {}", job.name, e)

    def _load_or_default(self) -> AppConfig:
        try:
            config = load_config()
            self.config_error = None
            return config
        except ConfigError as e:
            logger.error("Config invalid at startup; API stays up, scheduling disabled: {}", e)
            self.config_error = str(e)
            self._backup_invalid_config()
            from reportflow.core.config.defaults import default_config

            return default_config()

    @staticmethod
    def _backup_invalid_config() -> None:
        """Preserve the broken file — a later Settings save would silently overwrite it."""
        src = paths.config_file()
        if not src.exists():
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = src.with_name(f"{src.name}.invalid-{stamp}")
        try:
            backup.write_bytes(src.read_bytes())
            logger.warning("Backed up the invalid config to {}", backup)
        except OSError as e:
            logger.error("Could not back up the invalid config: {}", e)

    def reload(self) -> None:
        with self._lock:
            self.config = load_config()
            self.config_error = None
            self.scheduler.rebuild(self.config)

    def save_jobs(self, jobs: list[JobConfig]) -> None:
        """Validate (uniqueness), persist, and re-schedule with the new job list."""
        with self._lock:
            data = self.config.model_dump(mode="python", by_alias=True)
            data["job"] = [j.model_dump(mode="python", by_alias=True) for j in jobs]
            new_config = AppConfig.model_validate(data)
            save_config(new_config)
            self.config = new_config
            self.config_error = None
            self.scheduler.rebuild(new_config)

    def save_email_groups(self, groups: list[dict[str, Any]]) -> None:
        """Replace Settings → Email groups. A group with ``renamed_from`` keeps every job
        that used the old name pointing at it; deleting a group still in use is refused
        (:class:`GroupInUseError`) rather than silently emptying a job's To."""
        with self._lock:
            renames = {
                str(g["renamed_from"]).strip().casefold(): str(g["name"]).strip()
                for g in groups
                if g.get("renamed_from")
            }
            kept = {str(g["name"]).strip().casefold() for g in groups}
            in_use = {
                old.name: self.config.jobs_using_group(old.name)
                for old in self.config.email.groups
                if old.name.casefold() not in kept and old.name.casefold() not in renames
            }
            in_use = {name: jobs for name, jobs in in_use.items() if jobs}
            if in_use:
                raise GroupInUseError(in_use)
            data = self.config.model_dump(mode="python", by_alias=True)
            data["email"]["groups"] = [
                {"name": g["name"], "members": g.get("members") or []} for g in groups
            ]
            for job in data["job"]:
                for side in ("prod", "test"):
                    for key in RECIPIENT_FIELDS:
                        # A renamed group keeps its place in the list.
                        job[side][key] = [
                            {"group": renames.get(e["group"].casefold(), e["group"])}
                            if isinstance(e, dict)
                            else e
                            for e in job[side][key]
                        ]
            new_config = AppConfig.model_validate(data)
            save_config(new_config)
            self.config = new_config
            self.config_error = None
            self.scheduler.rebuild(new_config)

    def save_settings(self, sections: dict[str, Any]) -> None:
        """Merge the given non-job sections (app/smtp/ui/email/test) into the config,
        validate, persist, and re-schedule. Jobs are never touched here."""
        allowed = {"app", "smtp", "ui", "email", "test"}
        unknown = set(sections) - allowed
        if unknown:
            raise ValueError(f"unknown settings section(s): {sorted(unknown)}")
        with self._lock:
            data = self.config.model_dump(mode="python", by_alias=True)
            for key, value in sections.items():
                data[key] = value
            new_config = AppConfig.model_validate(data)
            save_config(new_config)
            self.config = new_config
            self.config_error = None
            self.scheduler.rebuild(new_config)
        self._apply_log_level()

    def _apply_log_level(self) -> None:
        from reportflow.core.logging_setup import reconfigure

        reconfigure(
            "service",
            level="DEBUG" if self.config.app.debug_logging else "INFO",
            retention_days=self.config.app.log_retention_days,
        )


# --- request/response models ---------------------------------------------------


class SheetsRequest(BaseModel):
    path: str


class EmailPreviewRequest(BaseModel):
    job_name: str | None = None


class SendTestEmailRequest(BaseModel):
    """One sample of a job's email, from the template editor (nothing needs to be saved)."""

    to: EmailStr
    template: str
    job_name: str = ""
    subject: str | None = None
    stage: Literal["testing", "live"] = "testing"
    sheet_names: list[str] = Field(default_factory=list)
    workbooks: list[str] = Field(default_factory=list)


class SettingsUpdate(BaseModel):
    app: dict[str, Any] | None = None
    smtp: dict[str, Any] | None = None
    ui: dict[str, Any] | None = None
    email: dict[str, Any] | None = None
    test: dict[str, Any] | None = None


class SmtpPasswordUpdate(BaseModel):
    password: str


class ServiceAccountUpdate(BaseModel):
    user: str
    password: str


class DevBundleRequest(BaseModel):
    note: str = ""


class StageUpdate(BaseModel):
    stage: Literal["testing", "live"]


class PurgeRequest(BaseModel):
    older_than_days: int | None = Field(default=None, ge=1)
    all: bool = False


class SmtpTestRequest(BaseModel):
    host: str = ""
    port: int = 587
    use_starttls: bool = True
    use_ssl: bool = False
    from_address: str = ""
    username: str | None = None
    password: str | None = None  # None/empty -> fall back to the stored secret


class TemplateCheckRequest(BaseModel):
    path: str


class EmailGroupUpdate(BaseModel):
    name: str
    members: list[str] = Field(default_factory=list)
    # The group's previous name when it was renamed: jobs follow it to the new name.
    renamed_from: str | None = None


class EmailGroupsUpdate(BaseModel):
    groups: list[EmailGroupUpdate]


class EmailTemplateUpdate(BaseModel):
    content: str


class StopRequest(BaseModel):
    by: str = ""  # the Windows user who pressed Stop (display only: localhost API)


class JobOrder(BaseModel):
    """Every job's name, in the order the dashboard lists them."""

    names: list[str]


class RunResponse(BaseModel):
    run_id: str
    status: str = "running"


# --- app factory ---------------------------------------------------------------


def create_app(state: ServiceState | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        st: ServiceState = app.state.svc
        st.scheduler.start()
        st.scheduler.rebuild(st.config)
        # Catch-up sweep in a worker thread so a big backlog can't delay startup.
        threading.Thread(target=st.run_maintenance, name="startup-maintenance", daemon=True).start()
        logger.info("Service started (version {})", __version__)
        try:
            yield
        finally:
            st.scheduler.shutdown()
            # In-flight runs are ended and recorded as interrupted (their Excel closed)
            # rather than left "running" forever; anything a hard stop still cuts off is
            # recovered at the next start (Launcher.recover_interrupted).
            st.launcher.shutdown(grace=8.0)
            logger.info("Service stopped")

    app = FastAPI(title="ReportFlow Service", version=__version__, lifespan=lifespan)
    app.state.svc = state or ServiceState()

    def svc() -> ServiceState:
        return app.state.svc

    def _require_job(name: str) -> JobConfig:
        job = svc().config.job(name)
        if job is None:
            raise HTTPException(status_code=404, detail=f"unknown job: {name}")
        return job

    def _job_summary(job: JobConfig, next_runs: dict[str, str] | None = None) -> dict[str, Any]:
        latest = svc().run_store.latest_for_job(job.name)
        last_failure = svc().run_store.latest_failure_for_job(job.name)
        last_success = svc().run_store.latest_success_for_job(job.name)
        if next_runs is None:
            next_runs = svc().scheduler.next_run_times()
        # 0.17: the last run in plain words, for the card's failure line and tooltip.
        plain = (
            explain.run_or_raw(latest)
            if latest and latest.status is not RunStatus.RUNNING
            else None
        )
        return {
            "name": job.name,
            "enabled": job.enabled,
            "stage": job.stage,
            # Who "Move to production" will email: groups expanded, each address once.
            "prod_recipients": resolve(job.prod, svc().config.email.groups).all_addresses(),
            "schedule_crons": job.schedule_crons,
            # Saved rules that can't run, in plain words: the service skips them, the card says so.
            "schedule_problems": cron_rules.problems(job.schedule_crons),
            "workbook_count": len(job.workbooks),
            "sheet_count": len(job.sheet_names),
            "next_run_at": next_runs.get(job.name),
            "last_status": str(latest.status) if latest else None,
            "last_run_at": latest.started_at if latest else None,
            "last_failure_at": last_failure.started_at if last_failure else None,
            "last_output_xlsx": last_success.output_xlsx if last_success else None,
            "last_email_note": latest.email_note if latest else None,
            "last_email_failed": bool(latest and (latest.email_note or "").startswith("failed:")),
            "last_run_id": latest.run_id if latest else None,
            "last_headline": plain.headline if plain else None,
            "last_todo": plain.todo if plain else None,
            # 0.16: what the job's in-flight run is doing (None when it has none) — phase,
            # why it waits, the worker's current step, who asked it to stop.
            "active": svc().launcher.live_for_job(job.name),
        }

    # -- system ----------------------------------------------------------------

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__}

    @app.get("/system/status")
    def system_status() -> dict[str, Any]:
        username = os.environ.get("USERNAME", "")
        return {
            "version": __version__,
            "active_runs": svc().launcher.active_run_ids(),
            "queued_runs": svc().launcher.queued_run_ids(),
            "scheduled_jobs": svc().scheduler.scheduled_job_names(),
            "job_count": len(svc().config.jobs),
            "config_error": svc().config_error,
            # The Windows identity the service (and thus its Excel workers) runs as. A name
            # ending in "$" is the machine account (LocalSystem), under which VSTO add-ins
            # like PI DataLink cannot load — the UI warns about this.
            "service_account": f"{os.environ.get('USERDOMAIN', '')}\\{username}".strip("\\"),
            "service_account_is_system": username.endswith("$"),
        }

    @app.get("/system/service-account")
    def get_service_account() -> dict[str, Any]:
        from reportflow.service.service_account import current_account

        return current_account()

    @app.post("/system/service-account")
    def set_service_account(update: ServiceAccountUpdate) -> dict[str, Any]:
        from reportflow.service.service_account import (
            ServiceAccountError,
            apply_service_account,
            validate_credentials,
        )

        logger.info("API: service-account change requested")  # never log the credentials
        busy = sorted(svc().launcher.inflight_job_names())
        if busy:
            # Switching accounts restarts the service, which would cut these runs off.
            raise HTTPException(
                status_code=409,
                detail=f"Wait for the running job(s) to finish first: {', '.join(busy)}. "
                "Changing the account restarts the service.",
            )
        try:
            validate_credentials(update.user, update.password)
            account = apply_service_account(update.user, update.password)
        except ServiceAccountError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"ok": True, "account": account, "restarting": True}

    # PI DataLink loads only when VSTO trusts it AND Excel hasn't switched it off (Disabled
    # Items, after a crash). Both live in the CURRENT account's HKCU, so these must run in the
    # service process — which runs as the service account the workers (and their Excel) use.
    @app.get("/system/pi-trust")
    def get_pi_trust() -> dict[str, Any]:
        from reportflow.core import excel_disabled, vsto_trust
        from reportflow.service.service_account import current_account

        disabled = excel_disabled.disabled_pi_addins()
        off = {excel_disabled.addin_key(name) for name in disabled}
        addins = [
            {**row, "disabled": excel_disabled.addin_key(row["name"]) in off}
            for row in vsto_trust.trust_status()
        ]
        return {"account": current_account()["account"], "addins": addins, "disabled": disabled}

    @app.post("/system/pi-trust")
    def apply_pi_trust() -> dict[str, Any]:
        """Settings → Fix PI DataLink: trust the PI add-ins and take them off Excel's
        Disabled Items list, for the service account."""
        from reportflow.core.pi_fix import fix_pi_datalink
        from reportflow.service.service_account import current_account

        account = current_account()["account"]
        logger.info("API: fix PI DataLink for {}", account)
        fix = fix_pi_datalink()
        for row in fix.results:
            logger.info("PI add-in {!r} ({}): {}", row["label"], row["manifest"], row["result"])
        for name in fix.reenabled:
            logger.info("PI add-in {!r}: taken off Excel's Disabled Items list", name)
        for problem in fix.reenable_failed:
            logger.warning("Could not take a PI add-in off Excel's Disabled Items: {}", problem)
        return {
            "account": account,
            "results": fix.results,
            "reenabled": fix.reenabled,
            "reenable_failed": fix.reenable_failed,
        }

    @app.put("/email-groups")
    def update_email_groups(update: EmailGroupsUpdate) -> dict[str, Any]:
        logger.info("API: email groups update ({} group(s))", len(update.groups))
        try:
            svc().save_email_groups([g.model_dump() for g in update.groups])
        except GroupInUseError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except Exception as e:  # noqa: BLE001 — validation / write error -> 400
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"ok": True, "groups": [g.name for g in svc().config.email.groups]}

    @app.get("/config")
    def get_config() -> dict[str, Any]:
        return redact_config(svc().config)

    @app.post("/config/reload")
    def reload_config() -> dict[str, Any]:
        try:
            svc().reload()
        except ConfigError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"ok": True, "job_count": len(svc().config.jobs)}

    @app.put("/settings")
    def update_settings(update: SettingsUpdate) -> dict[str, Any]:
        sections = {k: v for k, v in update.model_dump().items() if v is not None}
        logger.info("API: settings update for section(s) {}", sorted(sections))
        if not sections:
            raise HTTPException(status_code=400, detail="no settings sections provided")
        try:
            svc().save_settings(sections)
        except Exception as e:  # noqa: BLE001 — validation / write error -> 400
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"ok": True, "sections": sorted(sections)}

    @app.get("/system/smtp-password")
    def smtp_password_status() -> dict[str, Any]:
        return {"set": secrets.has_secret(SMTP_PASSWORD_KEY)}

    @app.post("/system/smtp-password")
    def set_smtp_password(update: SmtpPasswordUpdate) -> dict[str, Any]:
        if not update.password:
            raise HTTPException(status_code=400, detail="password must not be empty")
        secrets.set_secret(SMTP_PASSWORD_KEY, update.password)
        return {"ok": True, "set": True}

    @app.delete("/system/smtp-password")
    def clear_smtp_password() -> dict[str, Any]:
        secrets.delete_secret(SMTP_PASSWORD_KEY)
        return {"ok": True, "set": False}

    @app.post("/system/smtp-test")
    def smtp_test(req: SmtpTestRequest) -> dict[str, Any]:
        from reportflow.core.config.models import SmtpConfig
        from reportflow.core.email.sender import test_smtp_connection

        try:
            smtp = SmtpConfig.model_validate(req.model_dump(exclude={"password"}))
            test_smtp_connection(smtp, req.password or None)
        except Exception as e:  # noqa: BLE001 — surface the reason to the UI
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"ok": True}

    @app.post("/system/purge-logs")
    def purge_logs_endpoint(req: PurgeRequest) -> dict[str, Any]:
        """Delete old (or ALL) run folders, bundles, and rotated logs; returns stats."""
        from reportflow.core.maintenance import purge_logs

        st = svc()
        if not req.all and req.older_than_days is None:
            raise HTTPException(status_code=400, detail="pass older_than_days or all=true")
        logger.info("API: log purge requested ({})", "ALL" if req.all else req.older_than_days)
        stats = purge_logs(
            req.older_than_days,
            everything=req.all,
            active_run_ids=set(st.launcher.inflight_run_ids()),  # waiting ones too
            run_store=st.run_store,
        )
        return {"ok": True, **stats.as_dict()}

    @app.get("/system/logs")
    def system_logs(process: str = "service", tail: int = 500) -> dict[str, Any]:
        if process not in ("service", "worker", "ui"):
            raise HTTPException(status_code=400, detail=f"unknown process: {process}")
        log_path = paths.logs_dir() / process / f"{process}.log"
        if not log_path.exists():
            return {"process": process, "log": ""}
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return {"process": process, "log": "\n".join(lines[-min(tail, 5000) :])}

    # -- jobs ------------------------------------------------------------------

    @app.get("/jobs")
    def list_jobs() -> list[dict[str, Any]]:
        next_runs = svc().scheduler.next_run_times()  # one scheduler read for the whole list
        return [_job_summary(j, next_runs) for j in svc().config.jobs]

    @app.get("/jobs/{name}")
    def get_job(name: str) -> dict[str, Any]:
        job = _require_job(name)
        return {"job": job.model_dump(mode="json"), "summary": _job_summary(job)}

    @app.post("/jobs", status_code=201)
    def create_job(job: JobConfig) -> dict[str, Any]:
        logger.info("API: create job {!r}", job.name)
        if svc().config.job(job.name) is not None:
            raise HTTPException(status_code=409, detail=f"job already exists: {job.name}")
        _refuse_bad_rules(job.schedule_crons)
        jobs = [*svc().config.jobs, job]
        _save_jobs_or_400(svc(), jobs)
        return {"ok": True, "name": job.name}

    @app.post("/jobs/reorder")
    def reorder_jobs(order: JobOrder) -> dict[str, Any]:
        """Save the dashboard's order (dragged cards). ``names`` must name every job once —
        a job added or removed meanwhile (another window) gets 409, and the UI reloads."""
        jobs = svc().config.jobs
        by_key = {j.name.casefold(): j for j in jobs}
        keys = [n.casefold() for n in order.names]
        if len(keys) != len(set(keys)) or set(keys) != set(by_key):
            raise HTTPException(status_code=409, detail="the job list changed — reload it")
        logger.info("API: reorder jobs")
        _save_jobs_or_400(svc(), [by_key[k] for k in keys])
        return {"ok": True}

    @app.put("/jobs/{name}")
    def update_job(name: str, job: JobConfig) -> dict[str, Any]:
        """Replace a job. A different ``job.name`` renames it: history and the job's own
        email template follow the new name."""
        logger.info("API: update job {!r}", name)
        current = _require_job(name)
        # Only rules that are new here: a job saved with a bad one (0.17.0 took any) must still
        # pause, resume, rename and take every other change.
        _refuse_bad_rules([c for c in job.schedule_crons if c not in current.schedule_crons])
        if job.name == current.name:
            jobs = [job if j.name.casefold() == name.casefold() else j for j in svc().config.jobs]
            _save_jobs_or_400(svc(), jobs)
            return {"ok": True, "name": job.name}
        return _rename_job(current, job)

    def _rename_job(current: JobConfig, job: JobConfig) -> dict[str, Any]:
        st = svc()
        logger.info("API: rename job {!r} -> {!r}", current.name, job.name)
        clash = st.config.job(job.name)
        if clash is not None and clash.name != current.name:
            raise HTTPException(status_code=409, detail=f"job already exists: {job.name}")
        if current.name in st.launcher.inflight_job_names():
            # A queued/running run still writes history under the old name.
            raise HTTPException(
                status_code=409, detail=f"{current.name} is running — rename it when it finishes"
            )
        # The per-job template file is named after the job; a linked external file isn't.
        old_tpl = _job_template_path(current)
        moves_template = (
            job.email_template_path is not None
            and Path(job.email_template_path) == old_tpl
            and old_tpl.exists()
        )
        new_tpl = _job_template_path(job)
        # Windows paths are case-insensitive: a case-only rename is the same file.
        same_file = str(old_tpl).casefold() == str(new_tpl).casefold()
        if moves_template:
            if not same_file:
                shutil.copyfile(old_tpl, new_tpl)  # copy first: a failed save loses nothing
            job = job.model_copy(update={"email_template_path": new_tpl})
        jobs = [job if j.name == current.name else j for j in st.config.jobs]
        try:
            _save_jobs_or_400(st, jobs)
        except HTTPException:
            if moves_template and not same_file:
                new_tpl.unlink(missing_ok=True)
            raise
        if moves_template:
            if same_file:
                os.replace(old_tpl, new_tpl)  # just the letter case
            else:
                old_tpl.unlink(missing_ok=True)
        moved = st.run_store.rename_job(current.name, job.name)
        logger.info("Renamed job {!r} -> {!r} ({} history row(s))", current.name, job.name, moved)
        return {"ok": True, "name": job.name, "renamed_from": current.name}

    @app.delete("/jobs/{name}")
    def delete_job(name: str) -> dict[str, Any]:
        logger.info("API: delete job {!r}", name)
        job = _require_job(name)
        if job.name in svc().launcher.inflight_job_names():
            raise HTTPException(
                status_code=409, detail=f"'{job.name}' is running — stop it or let it finish first"
            )
        jobs = [j for j in svc().config.jobs if j.name.casefold() != name.casefold()]
        _save_jobs_or_400(svc(), jobs)
        return {"ok": True}

    @app.post("/jobs/{name}/run", response_model=RunResponse)
    def run_job(name: str) -> RunResponse:
        # The job's stage decides recipients: testing -> test recipients, live -> production.
        logger.info("API: manual run requested for {!r}", name)
        _require_job(name)
        return RunResponse(run_id=_submit(name, RunTrigger.MANUAL))

    @app.post("/jobs/{name}/dry-run", response_model=RunResponse)
    def dry_run_job(name: str) -> RunResponse:
        # Build + validate the report (so the #NAME?/error-cell scan runs) but never email.
        logger.info("API: build-only run requested for {!r}", name)
        _require_job(name)
        return RunResponse(run_id=_submit(name, RunTrigger.DRY_RUN))

    def _submit(name: str, trigger: RunTrigger) -> str:
        try:
            return svc().launcher.submit_job_by_name(name, trigger)
        except JobBusyError as e:  # one run per job at a time (0.16)
            raise HTTPException(status_code=409, detail=str(e)) from e
        except ServiceClosingError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e

    @app.post("/jobs/{name}/stage")
    def set_job_stage(name: str, update: StageUpdate) -> dict[str, Any]:
        # Promote to live / demote to testing; persists and applies to the NEXT run.
        logger.info("API: stage change for {!r} -> {}", name, update.stage)
        job = _require_job(name)
        updated = job.model_copy(update={"stage": update.stage})
        jobs = [updated if j.name.casefold() == name.casefold() else j for j in svc().config.jobs]
        _save_jobs_or_400(svc(), jobs)
        return {"ok": True, "name": job.name, "stage": update.stage}

    def _job_template_path(job: JobConfig) -> Path:
        return paths.templates_dir() / "jobs" / f"{job.name}.html"

    @app.get("/jobs/{name}/email-template")
    def get_email_template(name: str) -> dict[str, Any]:
        job = _require_job(name)
        # Prefer the job's configured template; fall back to the conventional per-job file.
        own = _job_template_path(job)
        path = Path(job.email_template_path) if job.email_template_path else own
        # "Linked": the job points at the user's own file, re-read on every run.
        linked = str(path).casefold() != str(own).casefold()
        if path.exists():
            content = path.read_text(encoding="utf-8", errors="replace")
            return {"content": content, "exists": True, "linked": linked, "path": str(path)}
        return {"content": "", "exists": False, "linked": linked, "path": str(path)}

    @app.put("/jobs/{name}/email-template")
    def put_email_template(name: str, update: EmailTemplateUpdate) -> dict[str, Any]:
        job = _require_job(name)
        path = _job_template_path(job)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(update.content, encoding="utf-8")
        if job.email_template_path != path:
            updated = job.model_copy(update={"email_template_path": path})
            jobs = [
                updated if j.name.casefold() == name.casefold() else j for j in svc().config.jobs
            ]
            _save_jobs_or_400(svc(), jobs)
        return {"ok": True, "path": str(path)}

    # -- runs ------------------------------------------------------------------

    @app.get("/runs")
    def list_runs(job: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return [r.model_dump(mode="json") for r in svc().run_store.list(job, min(limit, 500))]

    @app.get("/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        rec = svc().run_store.get(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="unknown run")
        return {**rec.model_dump(mode="json"), "live": svc().launcher.live(run_id)}

    @app.post("/runs/{run_id}/stop", status_code=202)
    def stop_run(run_id: str, request: StopRequest) -> dict[str, Any]:
        """Stop a waiting or running run: its worker is killed, then its Excel, and it is
        recorded as Stopped — never emailed. A "running" row with no run behind it (left by
        an old crash) is simply marked Stopped."""
        st = svc()
        by = request.by.strip() or "someone"
        try:
            phase = st.launcher.stop(run_id, by)
        except StopRefusedError as e:
            raise HTTPException(status_code=409, detail=f"Can't stop this run: {e}") from e
        except KeyError:
            rec = st.run_store.get(run_id)
            if rec is None:
                raise HTTPException(status_code=404, detail="unknown run") from None
            if rec.status is not RunStatus.RUNNING:
                raise HTTPException(
                    status_code=409, detail=f"This run already finished ({rec.status})."
                ) from None
            rec.status = RunStatus.STOPPED
            rec.finished_at = datetime.now().isoformat(timespec="seconds")
            rec.error_summary = f"Marked as stopped by {by} (the run was no longer active)"
            rec.email_note = "not sent — stopped"
            st.run_store.upsert(rec)
            logger.info("API: orphaned run {} marked stopped by {}", run_id, by)
            return {"run_id": run_id, "status": "stopped", "phase": "none"}
        logger.info("API: stop requested for run {} by {}", run_id, by)
        return {"run_id": run_id, "status": "stopping", "phase": phase}

    @app.get("/runs/{run_id}/log")
    def get_run_log(run_id: str, tail: int = 400) -> dict[str, Any]:
        rec = svc().run_store.get(run_id)
        if rec is None or not rec.worker_log_path:
            raise HTTPException(status_code=404, detail="no log for run")
        path = Path(rec.worker_log_path)
        if not path.exists():
            return {"run_id": run_id, "log": ""}
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return {"run_id": run_id, "log": "\n".join(lines[-tail:])}

    # -- workbook / email ------------------------------------------------------

    @app.post("/workbook/sheets")
    def workbook_sheets(req: SheetsRequest) -> dict[str, Any]:
        try:
            return {"sheets": discover_sheets(Path(req.path))}
        except WorkbookNotFound as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        except WorkbookError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    @app.post("/email/template-check")
    def email_template_check(req: TemplateCheckRequest) -> dict[str, Any]:
        """Can the SERVICE read and render this file? It runs as its own Windows account,
        so a file the user can open may still be out of its reach."""
        path = Path(req.path)
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise HTTPException(
                status_code=400, detail=f"the ReportFlow service cannot read {path}: {e}"
            ) from e
        try:
            render_email(source, sample_context())
        except Exception as e:  # noqa: BLE001 — surface the template error to the author
            raise HTTPException(status_code=400, detail=f"the template does not render: {e}") from e
        return {"ok": True}

    @app.post("/email/preview")
    def email_preview(req: EmailPreviewRequest) -> dict[str, Any]:
        job = svc().config.job(req.job_name) if req.job_name else None
        html = render_email(resolve_template(job, svc().config), sample_context(job))
        return {"html": html}

    @app.post("/email/send-test")
    def email_send_test(req: SendTestEmailRequest) -> dict[str, Any]:
        from reportflow.core.email.sender import send_template_test

        try:
            send_template_test(
                svc().config,
                to=str(req.to),
                template=req.template,
                job_name=req.job_name,
                subject=req.subject,
                is_test=req.stage == "testing",
                sheet_names=req.sheet_names,
                workbooks=req.workbooks,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:  # noqa: BLE001 — the mail server's reason, for the user
            raise HTTPException(status_code=502, detail=f"The email server refused it: {e}") from e
        return {"ok": True, "to": str(req.to)}

    def _bundle_metadata(note: str) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "hostname": os.environ.get("COMPUTERNAME", "host"),
            "windows_user": os.environ.get("USERNAME", "unknown"),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }
        if note.strip():
            metadata["note"] = note.strip()
        return metadata

    @app.post("/system/send-dev-logs")
    def send_dev_logs(req: DevBundleRequest | None = None) -> dict[str, Any]:
        st = svc()
        if not st.config.test.developer_bundle_recipients:
            raise HTTPException(status_code=400, detail="no developer_bundle_recipients configured")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        bundle = paths.state_dir() / "bundles" / f"reportflow_logs_{stamp}.zip"
        metadata = _bundle_metadata(req.note if req else "")
        build_log_bundle(bundle, st.config, metadata=metadata)
        try:
            recipients = send_dev_log_bundle(st.config, bundle, metadata)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=f"failed to send: {e}") from e
        return {"ok": True, "recipients": recipients, "bundle": str(bundle)}

    @app.post("/system/export-logs")
    def export_logs(req: DevBundleRequest | None = None) -> dict[str, Any]:
        """Build the diagnostic zip on disk WITHOUT emailing it — for when SMTP is down and
        the logs must be sent to the developer by hand."""
        st = svc()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        bundle = paths.state_dir() / "bundles" / f"reportflow_logs_{stamp}.zip"
        metadata = _bundle_metadata(req.note if req else "")
        build_log_bundle(bundle, st.config, metadata=metadata)
        logger.info("API: exported diagnostic bundle to {}", bundle)
        return {"ok": True, "bundle": str(bundle)}

    return app


def _refuse_bad_rules(crons: list[str]) -> None:
    """400 for a schedule rule that can't run — it used to be saved and never start the job."""
    problems = cron_rules.problems(crons)
    if problems:
        raise HTTPException(status_code=400, detail=problems[0])


def _save_jobs_or_400(state: ServiceState, jobs: list[JobConfig]) -> None:
    try:
        state.save_jobs(jobs)
    except Exception as e:  # noqa: BLE001 — validation / write error -> 400
        raise HTTPException(status_code=400, detail=str(e)) from e
