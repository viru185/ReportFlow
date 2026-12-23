"""What a schedule rule means: standard cron, or a refusal a plant user can act on."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from apscheduler.triggers.cron import CronTrigger

from reportflow.core.cron import numbered_days, parse, problems, visible

WEEKDAYS = "mon,tue,wed,thu,fri"


def _days(expr: str) -> set[str]:
    """The weekdays ``expr`` runs on."""
    text = parse(expr).day_of_week
    return set("sun,mon,tue,wed,thu,fri,sat".split(",") if text == "*" else text.split(","))


@pytest.mark.parametrize(
    ("weekday", "days"),
    [
        # Numbers are standard cron's. 0.17.0 counted from 0 = Monday: every one a day late.
        ("1", "mon"),
        ("5", "fri"),
        ("0", "sun"),
        ("7", "sun"),
        ("1-5", WEEKDAYS),
        ("0,6", "sun,sat"),
        ("6-7", "sat,sun"),
        ("5-1", "fri,sat,sun,mon"),
        ("1-7", "sun,mon,tue,wed,thu,fri,sat"),
        ("0-7", "sun,mon,tue,wed,thu,fri,sat"),
        ("*/2", "sun,tue,thu,sat"),
        ("1-5/2", "mon,wed,fri"),
        ("*/7", "sun"),
        # Names: any case, any length, and a range may go on over the weekend.
        ("MON-FRI", WEEKDAYS),
        ("Monday", "mon"),
        ("tues", "tue"),
        ("Mon-Friday", WEEKDAYS),
        ("SAT-SUN", "sat,sun"),
        ("SUN-THU", "sun,mon,tue,wed,thu"),
        ("SUN-FRI", "sun,mon,tue,wed,thu,fri"),
        ("FRI-MON", "fri,sat,sun,mon"),
        ("MON-SUN", "sun,mon,tue,wed,thu,fri,sat"),
        ("MON-5", WEEKDAYS),
        # 0.17.0 read only the names these start with: MON-FRI every day, the others Mondays.
        ("MON-FRI/2", "mon,wed,fri"),
        ("MON/2", "mon,wed,fri"),
        ("MON;WED;FRI", "mon,wed,fri"),
        ("MON/WED/FRI", "mon,wed,fri"),
        ("MON&FRI", "mon,fri"),
        ("MON\u2013FRI", WEEKDAYS),  # the long dash Word makes of "-"
        ("MON\u2014FRI", WEEKDAYS),
        ("Mon.-Fri.", WEEKDAYS),
    ],
)
def test_weekdays_mean_what_they_say(weekday, days):
    assert _days(f"0 6 * * {weekday}") == set(days.split(","))


@pytest.mark.parametrize(
    ("expr", "fields"),
    [
        ("0 6 * * *", ("0", "6", "*", "*", "*")),
        ("*/15 9-17 * * *", ("0,15,30,45", "9,10,11,12,13,14,15,16,17", "*", "*", "*")),
        ("5/20 0 1/10 JAN/3 *", ("5,25,45", "0", "1,11,21,31", "1,4,7,10", "*")),
        ("00 06 01,15 jan,JULY *", ("0", "6", "1,15", "1,7", "*")),
        ("0 6 1\u20135 JAN\u2013MAR *", ("0", "6", "1,2,3,4,5", "1,2,3", "*")),
        ("0 6 last,15 * *", ("0", "6", "15,last", "*", "*")),
        ("0 6 last-day,Last_Day_Of_Month * *", ("0", "6", "last", "*", "*")),
        # "Every 60 minutes" is the whole part: once, at its start.
        ("*/60 */24 */31 */12 *", ("0", "0", "1", "1", "*")),
        ("0-59 0-23/1 1-31 1-12 0-6", ("*", "*", "*", "*", "*")),
        # The nth Monday is a Monday among those seven days (day and weekday both match).
        ("0 6 * * MON#1", ("0", "6", "1,2,3,4,5,6,7", "*", "mon")),
        ("0 6 * * fri#1,fri#5", ("0", "6", "1,2,3,4,5,6,7,29,30,31", "*", "fri")),
        ("0 6 1-7 * MON", ("0", "6", "1,2,3,4,5,6,7", "*", "mon")),
        # … and with a day given as well, the days that are in both.
        ("0 6 1-7 * MON#1", ("0", "6", "1,2,3,4,5,6,7", "*", "mon")),
        ("0 6 6-9 * tue#2", ("0", "6", "8,9", "*", "tue")),
        ("0 6 1-14 * MON#1,MON#2", ("0", "6", ",".join(map(str, range(1, 15))), "*", "mon")),
        ("0 6 * * MON#1,FRI#1", ("0", "6", "1,2,3,4,5,6,7", "*", "mon,fri")),
        ("0 6 1-7 * MON#1,FRI", ("0", "6", "1,2,3,4,5,6,7", "*", "mon,fri")),
        # Pasted from a web page or chat: spaces that aren't, characters nobody can see.
        ("\ufeff0\u00a06 * * MON\u200b", ("0", "6", "*", "*", "mon")),
        ("\u200b 0 6\u200e * * \u202aMON\u2013FRI\u202c \u2060", ("0", "6", "*", "*", WEEKDAYS)),
    ],
)
def test_the_parts_become_plain_lists(expr, fields):
    assert tuple(parse(expr)) == fields


def test_every_rule_that_ran_right_before_still_runs_at_the_same_moments():
    """Rules saved with 0.17.0 and earlier (without weekday numbers, which were a day off),
    compared with the reading they had then — over a year end and both clock changes."""
    minutes = ["0", "*/7", "0/15,59", "10-50/20", "*"]
    hours = ["6", "*", "*/5", "8/2", "00,23", "1-3", "6-8/2", "2"]
    dates = ["*", "1", "01,15", "last", "Last-Day", "last,15", "lastday", "1-7", "1/7", "*/10"]
    dates += ["31", "last_day,3", "lastdayofmonth"]
    months = ["*", "3,11", "JAN", "mar-nov", "Dec.", "*/5", "1-12/11"]
    weekdays = ["*", "MON", "mon-fri", "SAT-SUN", "Sun,mon", "MON;", "Tue.", "FRI,FRI", "SAT,*"]
    zone = ZoneInfo("America/New_York")
    starts = [datetime(2026, 12, 30, 23, 1), datetime(2027, 3, 13, 22), datetime(2027, 11, 6, 22)]
    fields = (minutes, hours, dates, months, weekdays)
    # The lists' lengths share no factor, so these are 200 different rules.
    rules = [" ".join(part[i % len(part)] for part in fields) for i in range(200)]
    # "#1" was ignored, so these ran right only because the days say the same.
    rules += ["0 6 1-7 * MON#1", "0 6 8-14 * TUE#2", "0 6 1,2,3 * mon#1,Fri#1", "0 6 29-31 * SAT#5"]
    checked = 0
    for expr in rules:
        before = CronTrigger.from_crontab(expr, timezone=zone)
        now = CronTrigger(**parse(expr)._asdict(), timezone=zone)
        for start in starts:
            moment = start.replace(tzinfo=zone)
            for _ in range(3):
                due = before.get_next_fire_time(None, moment)
                assert now.get_next_fire_time(None, moment) == due, expr
                if due is None:
                    break
                checked += 1
                moment = due.replace(microsecond=1)  # the next one after it
    assert checked > 1000


@pytest.mark.parametrize(
    ("expr", "says"),
    [
        ("0 25 * * *", "“0 25 * * *” — the hour (2nd part) must be 0-23, not “25”."),
        ("60 6 * * *", "the minute (1st part) must be 0-59, not “60”"),
        ("6:00 6 * * *", "the minute (1st part) must be 0-59, not “6:00”"),
        ("0 6 0 * *", "the day of the month (3rd part) must be 1-31"),
        ("0 6 L * *", "or last for the last day, not “L”"),
        ("0 6 15W * *", "or last for the last day, not “15W”"),
        ("0 6 last-1 * *", "or last for the last day, not “last-1”"),
        ("0 6 * 13 *", "the month (4th part) must be 1-12 or JAN-DEC, not “13”"),
        ("0 6 * * FUNDAY", "the weekday (5th part) must be MON-SUN"),
        ("0 6 * * 8", "(0 or 7 = Sunday, 1 = Monday), not “8”"),
        ("0 6 * * MO", "not “MO”"),
        ("0 6 * * FRIL", "not “FRIL”"),
        ("0 6 * * MON:FRI", "Put a comma between several values and - in a range."),
        ("0 6 * * MON-", "Put a comma between several values and - in a range."),
        ("0 6,,x * * *", "the hour (2nd part) must be 0-23, not “x”"),
        ("0 , * * *", "the hour (2nd part) must be 0-23, not “,”"),
        ("*-5 6 * * *", "the minute (1st part) must be 0-59, not “*-5”"),
        ("0 22-2 * * *", "can't go from 22 back to 2. Write 22-23,0-2."),
        ("0 6 25-5/2 * *", "can't go from 25 back to 5. Write 25-31/2,1-5/2."),
        ("0 6 * NOV-FEB *", "can't go from NOV back to FEB. Write NOV-DEC,JAN-FEB."),
        ("*/90 * * * *", "steps of 90: the number after / must be 1-60."),
        ("*/0 * * * *", "steps of 0: the number after / must be 1-60."),
        ("0 6 ? * MON", "write * instead of ?. Weekday numbers here: 0 or 7 = Sunday"),
        ("0 6 1 * ?", "write * instead of ?"),
        # Tools disagree on the numbers of "2#1", and one trigger can't be two different days.
        ("0 6 * * 1#1", "For the first Monday of a month write 1-7 as the day and MON as the"),
        ("0 6 * * MON#1,FRI#2", "0 6 1-7 * MON"),
        ("0 6 * * MON#1,FRI", "0 6 1-7 * MON"),
        ("0 6 15 * MON#1", "0 6 1-7 * MON"),
        ("0 6 1-7 * MON#1,FRI#2", "0 6 1-7 * MON"),
        ("0 6 last * MON#5", "0 6 1-7 * MON"),
        ("0 6 32 * MON#1", "the day of the month (3rd part) must be 1-31"),
        ("0 6 * * FUNDAY#1", "the weekday (5th part) must be MON-SUN"),
        ("0 6 lastweekday * *", "or last for the last day, not “lastweekday”"),
        ("0 6 * * MON#6", "0 6 1-7 * MON"),
        ("0 6 * *", "4 parts, but a rule needs 5: minute hour day month weekday"),
        ("0 0 6 * * *", "6 parts, but a rule needs 5"),
        ("0 6 * * MON, FRI", "One rule per line, no seconds, no spaces inside a part."),
        ("0 6 * * MON - FRI", "7 parts, but a rule needs 5"),
        ("0 6 * * MON; 0 7 * * TUE", "10 parts, but a rule needs 5"),
        ("@daily", "1 part, but a rule needs 5"),
        ("", "0 parts, but a rule needs 5"),
        ("\u00b2 6 * * *", "the minute (1st part) must be 0-59"),
        ("9" * 5000 + " 6 * * *", "the minute (1st part) must be 0-59, not “999"),
        ("*/" + "9" * 5000 + " 6 * * *", "the minute (1st part) must be 0-59, not “*/99"),
    ],
)
def test_a_rule_that_cant_run_says_which_part_and_what_to_write(expr, says):
    with pytest.raises(ValueError) as refused:
        parse(expr)
    message = str(refused.value)
    assert says in message
    assert message.startswith("“") and message.endswith(".")
    assert len(message) < 260


@pytest.mark.parametrize(
    "expr", ["0 6 31 2 *", "0 6 30 FEB *", "0 6 31 4,6,9,11 *", "0 6 30,31 2 MON"]
)
def test_a_day_that_never_comes_is_refused(expr):
    with pytest.raises(ValueError, match="never comes: there is no day 3[01] in month") as refused:
        parse(expr)
    assert "write last as the day" in str(refused.value)


@pytest.mark.parametrize(
    "expr",
    [
        "0 6 29 2 *",  # leap years
        "0 6 29 2 MON",
        "0 6 * 2 MON#5",
        "0 6 31 1-2 *",  # January has one
        "0 6 28,31 2 *",
        "0 6 last 2 *",
        "0 6 31,last 2 *",
    ],
)
def test_a_day_that_comes_now_and_then_is_fine(expr):
    trigger = CronTrigger(**parse(expr)._asdict())
    assert trigger.get_next_fire_time(None, datetime(2027, 1, 1).astimezone())


@pytest.mark.parametrize(
    ("expr", "days"),
    [
        ("0 6 * * 0-4", "Mon, Tue, Wed, Thu, Sun"),  # ran Monday to Friday up to 0.17.0
        ("0 6 * * 1", "Mon"),
        ("0 6 1-7 * 7", "Sun"),
        ("0 6 * * */2", "Tue, Thu, Sat, Sun"),
        ("0 6 * * MON,5", "Mon, Fri"),
        ("0 6 * * 6;0", "Sat, Sun"),
        # Nothing moved in these, or it is plain to see what they mean.
        ("0 6 * * 0-6", ""),
        ("0 6 * * *", ""),
        ("0 6 1-5 * *", ""),
        ("0 6 * * MON-FRI", ""),
        ("0 6 * * MON#1", ""),
        ("0 6 * * 8", ""),  # can't run: its problem is shown instead
        ("0 6 *", ""),
    ],
)
def test_the_days_of_weekday_numbers_can_be_shown(expr, days):
    assert numbered_days(expr) == days


def test_visible_drops_only_what_nobody_can_see():
    assert visible("0 6 * * MON \u200b") == "0 6 * * MON "
    assert visible("\ufeff0\u00a06\t1\u20135 * *") == "0\u00a06\t1\u20135 * *"


def test_problems_lists_only_the_rules_that_cant_run_in_order():
    found = problems(["0 6 * * *", "0 25 * * *", "0 6 * * 1-5", "0 6 31 2 *"])
    assert [text.split("”")[0] for text in found] == ["“0 25 * * *", "“0 6 31 2 *"]
    assert problems([]) == []
