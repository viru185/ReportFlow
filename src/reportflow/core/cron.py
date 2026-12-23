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

# Word, Outlook and Teams turn "-" into a long dash; web pages and chats add characters nobody
# can see (zero-width spaces, text direction marks, soft hyphens).
_DASHES = str.maketrans("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-" * 7)
_UNSEEN = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]")
# Up to 0.17.0 whatever followed a name was ignored, so saved rules may have it: "MON;WED" and
# "MON/WED" mean a list (they ran on Mondays only), the dots of "Mon.-Fri." mean nothing.
_COMMA = re.compile(r";|(?<=[^\W\d_])[&+|/](?=[^\W\d_])")
_AFTER_NAME = re.compile(r"(?<=[^\W\d_])[^\w*?#/,-]+(?=[,-]|$)")
_ITEM = re.compile(r"(?:\*|(\w+)(?:-(\w+))?)(?:/(\d{1,9}))?")  # *, a or a-b; each with /n
_NTH_WEEKDAY = re.compile(r"([^\W\d_]+)#([1-5])")  # MON#1, the first Monday
_LAST_DAY = re.compile(r"last([-_]?day([-_]?of[-_]?month)?)?", re.IGNORECASE)
_BY_NUMBER = re.compile(r"(?:^|,)(?:\d|\*/)")  # a weekday part with 1, 1-5 or */2 in it


def parse(expr: str) -> CronFields:
    """What ``expr`` means, or a ValueError that tells the user what to change in it."""
    parts = _split(expr)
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


def visible(text: str) -> str:
    """``text`` without the characters nobody can see. For whoever takes over a typed rule: one
    of them between two spaces would count as a part of it in the job's settings."""
    return _UNSEEN.sub("", text)


def numbered_days(expr: str) -> str:
    """The days of a rule that gives its weekdays as numbers: "Mon, Tue, Wed, Thu, Sun" for
    "0 6 * * 0-4". "" for any other rule, for every day and for a rule that can't run.

    Up to 0.17.0 such a rule ran a day later, so whoever set one up has to be able to see the
    days it means now."""
    try:
        days = parse(expr).day_of_week.split(",")
    except ValueError:
        return ""
    if days == ["*"] or not _BY_NUMBER.search(_COMMA.sub(",", _split(expr)[4])):
        return ""
    monday_first = (*_WEEKDAY.names[1:], _WEEKDAY.names[0])
    return ", ".join(name[:3].capitalize() for name in monday_first if name[:3] in days)


def _split(expr: str) -> list[str]:
    return visible(expr).translate(_DASHES).split()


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
    days, has_last = _dates(day)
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


def _dates(day: str) -> tuple[set[int], bool]:
    """The numbers in the day of the month, and whether it also names the last day."""
    items = _items(_DAY, day)
    dates = [item for item in items if not _LAST_DAY.fullmatch(item)]
    return _numbers(_DAY, dates), len(dates) < len(items)


def _nth_weekday(day: str, weekday: str) -> tuple[str, str]:
    """``* MON#1`` (the first Monday) as the day and weekday that say the same: ``1-7 MON``.

    A day given as well must match too, as everywhere: ``1-7 MON#1`` is the first Monday (saved
    rules have it: #1 was ignored) and ``1-3 MON#1`` the first one if it comes that early."""
    refused = ValueError(
        f"“{_short(weekday)}” can't be used here. For the first Monday of a month write 1-7 as "
        "the day and MON as the weekday: 0 6 1-7 * MON."
    )
    given, has_last = _dates(day)
    dates: dict[int, set[int]] = {}  # each weekday's days of the month
    for item in _items(_WEEKDAY, weekday):
        nth = _NTH_WEEKDAY.fullmatch(item)
        if nth is None and "#" in item:
            raise refused  # 1#1: tools disagree on which day 1 is
        end = 7 * int(nth[2]) if nth else 0
        week = given & set(range(end - 6, end + 1)) if nth else given
        for number in _numbers(_WEEKDAY, [nth[1] if nth else item]):
            dates.setdefault(number % 7, set()).update(week)
    first, *others = dates.values()
    if has_last or not first or any(days != first for days in others):
        raise refused  # it never comes, or takes more than one rule
    return ",".join(map(str, sorted(first))), ",".join(map(str, dates))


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
