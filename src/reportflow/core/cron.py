"""What a schedule rule ("0 6 * * MON-FRI") means — one reading for the service and the editor.

The service builds its triggers from :func:`parse` and the editor checks every rule with it, so a
rule that can be saved also runs, on the days it says. Numbers are standard cron's: weekday 0 and
7 are Sunday, 1 is Monday. Never hand a rule to APScheduler's ``CronTrigger.from_crontab``: it
counts weekdays from 0 = Monday ("1-5" ran Tuesday to Saturday) and ignores what it can't read
after a name ("MON#1" and "MON;FRI" ran every Monday).

Pure (no Qt, no APScheduler). Errors are for plant users: which part is wrong, what to write.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple


class CronFields(NamedTuple):
    """The five parts of a rule, each "*" or a plain list ("0,30", "15,last", "mon,tue") —
    named and written as ``CronTrigger(**fields._asdict())`` takes them."""

    minute: str
    hour: str
    day: str
    month: str
    day_of_week: str


@dataclass(frozen=True)
class _Part:
    title: str  # what messages call it
    allowed: str
    first: int
    last: int
    names: tuple[str, ...] = ()  # in the order of their numbers

    @property
    def size(self) -> int:
        return self.last - self.first + 1


_MINUTE = _Part("the minute (1st part)", "0-59", 0, 59)
_HOUR = _Part("the hour (2nd part)", "0-23", 0, 23)
_DAY = _Part("the day of the month (3rd part)", "1-31, or last for the last day", 1, 31)
_MONTH = _Part(
    "the month (4th part)",
    "1-12 or JAN-DEC",
    1,
    12,
    (
        *("january", "february", "march", "april", "may", "june"),
        *("july", "august", "september", "october", "november", "december"),
    ),
)
_WEEKDAY = _Part(
    "the weekday (5th part)",
    "MON-SUN, or a number (0 or 7 = Sunday, 1 = Monday)",
    0,
    6,
    ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"),
)
_LONGEST_MONTH = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # 29 February does come

# Word, Outlook and Teams turn "-" into a long dash and add characters nobody can see.
_PASTED = str.maketrans(
    "\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-" * 7, "\u200b\u200c\u200d\u2060\ufeff"
)
# Up to 0.17.0 whatever followed a name was ignored, so saved rules may have it: "MON;WED" and
# "MON/WED" mean a list (they ran on Mondays only), the dots of "Mon.-Fri." mean nothing.
_COMMA = re.compile(r";|(?<=[^\W\d_])[&+|/](?=[^\W\d_])")
_AFTER_NAME = re.compile(r"(?<=[^\W\d_])[^\w*?#/,-]+(?=[,-]|$)")
_ITEM = re.compile(r"(?:\*|(\w+)(?:-(\w+))?)(?:/(\d{1,9}))?")  # *, a or a-b; each with /n
_NTH_WEEKDAY = re.compile(r"([^\W\d_]+)#([1-5])")  # MON#1, the first Monday


def parse(expr: str) -> CronFields:
    """What ``expr`` means, or a ValueError that tells the user what to change in it."""
    parts = expr.translate(_PASTED).split()
    try:
        return _read(parts)
    except ValueError as e:
        raise ValueError(f"“{_short(' '.join(parts), 60)}” — {e}") from None


def problems(exprs: Iterable[str]) -> list[str]:
    """What is wrong with each rule that can't run, in the order of the rules."""
    found: list[str] = []
    for expr in exprs:
        try:
            parse(expr)
        except ValueError as e:
            found.append(str(e))
    return found


def _read(parts: list[str]) -> CronFields:
    if len(parts) != 5:
        count = f"{len(parts)} part{'' if len(parts) == 1 else 's'}"
        hint = " One rule per line, no seconds, no spaces inside a part." if len(parts) > 5 else ""
        raise ValueError(
            f"{count}, but a rule needs 5: minute hour day month weekday, for example "
            f"0 6 * * MON-FRI.{hint}"
        )
    minute, hour, day, month, weekday = (
        _AFTER_NAME.sub("", _COMMA.sub(",", part)) for part in parts
    )
    if "?" in (day, weekday):  # from Quartz, where 1 is Sunday
        raise ValueError("write * instead of ?. Weekday numbers here: 0 or 7 = Sunday, 1 = Monday.")
    if "#" in weekday:
        day, weekday = _nth_weekday(day, weekday)

    minutes = _numbers(_MINUTE, _items(_MINUTE, minute))
    hours = _numbers(_HOUR, _items(_HOUR, hour))
    all_days = _items(_DAY, day)
    dates = [item for item in all_days if item.lower() not in ("last", "lastday")]
    has_last = len(dates) < len(all_days)
    days = _numbers(_DAY, dates)
    months = _numbers(_MONTH, _items(_MONTH, month))
    weekdays = {n % 7 for n in _numbers(_WEEKDAY, _items(_WEEKDAY, weekday))}
    if not has_last and min(days) > max(_LONGEST_MONTH[m - 1] for m in months):
        raise ValueError(
            f"this never comes: there is no day {min(days)} in month {month}. For the last day "
            "of a month write last as the day."
        )
    return CronFields(
        minute=_listed(_MINUTE, minutes),
        hour=_listed(_HOUR, hours),
        day=_listed(_DAY, days, "last" if has_last else ""),
        month=_listed(_MONTH, months),
        # As names, so APScheduler's own weekday numbers never apply.
        day_of_week="*"
        if len(weekdays) == _WEEKDAY.size
        else ",".join(name[:3] for n, name in enumerate(_WEEKDAY.names) if n in weekdays),
    )


def _items(part: _Part, text: str) -> list[str]:
    items = [item for item in text.split(",") if item]
    if not items:
        raise _wrong(part, text)
    return items


def _nth_weekday(day: str, weekday: str) -> tuple[str, str]:
    """``* MON#1`` (the first Monday) as the day and weekday that say the same: ``1-7 MON``."""
    hits = [_NTH_WEEKDAY.fullmatch(item) for item in weekday.split(",") if item]
    names = {hit[1].upper() if hit else "" for hit in hits}
    if day != "*" or len(names) != 1 or "" in names:
        raise ValueError(
            f"“{_short(weekday)}” can't be used here. For the first Monday of a month write 1-7 "
            "as the day and MON as the weekday: 0 6 1-7 * MON."
        )
    ends = [7 * int(hit[2]) for hit in hits if hit]
    return ",".join(f"{end - 6}-{min(end, _DAY.last)}" for end in ends), names.pop()


def _numbers(part: _Part, items: list[str]) -> set[int]:
    """The values ``items`` stand for. A weekday past Saturday counts on: 7 is Sunday again."""
    chosen: set[int] = set()
    for item in items:
        match = _ITEM.fullmatch(item)
        if match is None:
            raise _wrong(part, item)
        start, end, step = match.groups()
        first = part.first if start is None else _number(part, start)
        if end:
            last = _number(part, end)
        else:
            last = part.last if start is None or step else first  # "a/n" goes on to the end
        if first is None or last is None:
            raise _wrong(part, item)
        if last < first:
            if part is not _WEEKDAY:
                raise _backwards(part, start, end, f"/{step}" if step else "")
            last += _WEEKDAY.size  # FRI-MON goes on over the weekend
        every = int(step) if step else 1
        if not 1 <= every <= part.size:
            raise ValueError(
                f"{part.title} can't go in steps of {every}: the number after / must be "
                f"1-{part.size}."
            )
        chosen.update(range(first, last + 1, every))
    return chosen


def _number(part: _Part, word: str) -> int | None:
    """``word`` ("6", "MON", "Monday", "TUES") as this part's number, None when it isn't one."""
    if word.isdecimal():
        number = int(word) if len(word) < 10 else -1
        top = 7 if part is _WEEKDAY else part.last
        return number if part.first <= number <= top else None
    stem = word.lower().removesuffix("s")
    for number, name in enumerate(part.names, part.first):
        if len(stem) >= 3 and name.startswith(stem):
            return number
    return None


def _listed(part: _Part, numbers: set[int], also: str = "") -> str:
    if len(numbers) == part.size:
        return "*"
    return ",".join([*map(str, sorted(numbers)), *([also] if also else [])])


def _wrong(part: _Part, item: str) -> ValueError:
    hint = "" if item.isalnum() else " Put a comma between several values and - in a range."
    return ValueError(f"{part.title} must be {part.allowed}, not “{_short(item)}”.{hint}")


def _backwards(part: _Part, start: str, end: str, step: str) -> ValueError:
    first, last = ("JAN", "DEC") if start.isalpha() else (part.first, part.last)
    return ValueError(
        f"{part.title} can't go from {start} back to {end}. "
        f"Write {start}-{last}{step},{first}-{end}{step}."
    )


def _short(text: str, limit: int = 20) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
