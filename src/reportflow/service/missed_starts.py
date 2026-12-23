"""Finding the scheduled starts that never happened (0.17.1).

APScheduler only looks forward. A start it gets to more than five minutes late (the computer
slept) it drops, and one that fell due while ReportFlow wasn't running (a restart, an update, a
power cut) it never sees: the report just didn't come, with nothing in the run history. The
first kind it at least announces. For the second, the scheduler keeps a mark of when it was
last at work, and at the next start each job is asked for its latest start since then.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from apscheduler.triggers.base import BaseTrigger
from loguru import logger

from reportflow.core import paths

# A start this late is still made; a later one is reported instead (a morning report at night
# helps nobody).
GRACE = timedelta(minutes=5)
# How often the scheduler looks round at least. After a sleep it can take this long to notice that
# the computer is awake again, so APScheduler gets this much more: a start the computer was back
# for in time must not count as missed.
BEAT = timedelta(minutes=1)
# A start made this long after its time is a late one (see ``SchedulerService._made_before``).
LATE = timedelta(seconds=30)
# A missed start is no reason for an email when the job's next one comes this soon after it.
SOON = timedelta(hours=1)
_MINUTE = timedelta(minutes=1)


class EveryMinute(BaseTrigger):
    """A minute from now, whatever happened before. APScheduler's own interval trigger goes
    through every minute it missed, one by one — a clock that jumps by years stalls it."""

    def get_next_fire_time(self, previous_fire_time: datetime | None, now: datetime) -> datetime:
        return now + BEAT


class AliveMark:
    """When the scheduler was last at work: the time of an empty file."""

    def __init__(self) -> None:
        self._path = paths.state_dir() / "scheduler.alive"

    def read(self) -> datetime | None:
        try:
            return datetime.fromtimestamp(self._path.stat().st_mtime, UTC)
        except (OSError, OverflowError, ValueError):
            return None

    def touch(self) -> None:
        try:
            self._path.touch()
        except OSError as e:
            logger.debug("Could not note that the scheduler is alive: {}", e)


def last_due(trigger: Any, since: datetime, now: datetime) -> datetime | None:
    """The trigger's latest start from ``since`` up to ``now`` (UTC), or None.

    A trigger can only be asked for the first start from some moment on. Going through them all
    takes minutes for an every-minute rule after a month off, or when the clock jumped by
    years, so this halves the time in question instead: some 30 questions at the very most."""

    def first_from(moment: datetime) -> datetime | None:
        due = trigger.get_next_fire_time(None, moment)
        due = due.astimezone(UTC) if due is not None else None
        return due if due is not None and due <= now else None

    low = first_from(since)
    if low is None:
        return None
    high = now
    for _ in range(64):  # (rules have whole minutes; the limit is for odd clock changes)
        if high - low < _MINUTE:
            break
        middle = low + (high - low) / 2
        due = first_from(middle)
        if due is None:
            high = middle
        else:
            low = max(low, due)
    return low
