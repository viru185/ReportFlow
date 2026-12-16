"""Fix PI DataLink for the Windows account this process runs as: trust it, and take it off
Excel's Disabled Items list (0.16).

Two callers, one behaviour: Settings → Service account → **Fix PI DataLink** (in the service
process), and — when "Fix automatically before each run" is ticked (0.17, off by default) — every
run's worker, just before it starts Excel. Both run as the service account, so both change that
account's own settings (HKCU): no administrator rights, nobody has to log on as it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from reportflow.core import excel_disabled, vsto_trust


@dataclass
class PiFix:
    results: list[dict[str, Any]] = field(default_factory=list)  # trust_pi_addins rows
    trusted: list[str] = field(default_factory=list)  # newly trusted (labels)
    reenabled: list[str] = field(default_factory=list)  # taken off Disabled Items
    reenable_failed: list[str] = field(default_factory=list)  # "PI DataLink: <reason>"

    @property
    def trust_failed(self) -> list[str]:
        return [
            f"{r.get('label') or r['name']}: {str(r['result']).removeprefix('failed: ')}"
            for r in self.results
            if str(r["result"]).startswith("failed")
        ]

    @property
    def changed(self) -> bool:
        return bool(self.trusted or self.reenabled)

    def notes(self, account: str) -> list[str]:
        """One line per thing done or not done — for a run's warnings and the log."""
        lines = []
        if self.reenabled:
            lines.append(
                f"{', '.join(self.reenabled)} had been switched off by Excel for {account} (its "
                "Disabled Items list, after an Excel crash) — ReportFlow switched it back on "
                "before this run"
            )
        if self.trusted:
            lines.append(
                f"{', '.join(self.trusted)} wasn't trusted for {account} — ReportFlow trusted it "
                "before this run"
            )
        problems = self.trust_failed + self.reenable_failed
        if problems:
            lines.append(
                f"Could not fix PI DataLink automatically for {account}: {'; '.join(problems)} "
                "— see Settings → Service account"
            )
        return lines


def fix_pi_datalink() -> PiFix:
    """Trust every admin-installed PI add-in and take PI add-ins off Excel's Disabled Items,
    for the current account. Changes nothing that is already right."""
    fix = PiFix(results=vsto_trust.trust_pi_addins())
    fix.trusted = [
        str(r.get("label") or r["name"]) for r in fix.results if r["result"] == "trusted"
    ]
    fix.reenabled, fix.reenable_failed = excel_disabled.reenable_pi_addins()
    return fix
