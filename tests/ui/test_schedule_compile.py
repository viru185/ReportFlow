"""Round-trip tests for the pure schedule <-> cron helpers (no Qt)."""

from __future__ import annotations

import pytest

from reportflow.ui.schedule_compile import (
    ScheduleRule,
    compile_rules,
    describe,
    parse_crons,
    problem_lines,
)


def test_manual_round_trip():
    assert compile_rules([]) == []
    assert parse_crons([]) == []
    assert describe([]) == "Manual"


def test_daily_multiple_times():
    crons = compile_rules([ScheduleRule(kind="daily", times=["18:45", "06:15"])])
    assert crons == ["15 6 * * *", "45 18 * * *"]  # sorted by time

    [back] = parse_crons(crons)
    assert back.kind == "daily"
    assert back.times == ["06:15", "18:45"]
    assert describe(crons) == "Daily at 06:15, 18:45"


def test_weekly_round_trip():
    rule = ScheduleRule(kind="weekly", times=["06:00", "18:00"], weekdays=["WED", "MON"])
    crons = compile_rules([rule])
    assert crons == ["0 6 * * MON,WED", "0 18 * * MON,WED"]  # weekday order normalized

    [back] = parse_crons(crons)
    assert back.kind == "weekly"
    assert back.weekdays == ["MON", "WED"]
    assert back.times == ["06:00", "18:00"]
    assert describe(crons) == "Weekly Mon, Wed at 06:00, 18:00"


def test_monthly_round_trip():
    crons = compile_rules([ScheduleRule(kind="monthly", times=["07:30"], month_days=[15, 1])])
    assert crons == ["30 7 1,15 * *"]

    [back] = parse_crons(crons)
    assert back.kind == "monthly"
    assert back.month_days == [1, 15]
    assert describe(crons) == "Monthly day 1, 15 at 07:30"


def test_daily_plus_sunday_at_another_time():
    """The owner's case: one report daily AND on Sunday at a different time."""
    rules = [
        ScheduleRule(kind="daily", times=["06:00"]),
        ScheduleRule(kind="weekly", times=["10:00"], weekdays=["SUN"]),
    ]
    crons = compile_rules(rules)
    assert crons == ["0 6 * * *", "0 10 * * SUN"]
    assert [(r.kind, r.times) for r in parse_crons(crons)] == [
        ("daily", ["06:00"]),
        ("weekly", ["10:00"]),
    ]
    assert describe(crons) == "Daily at 06:00; Weekly Sun at 10:00"


def test_overlapping_rules_rejected():
    """Each cron is its own trigger — the same moment twice would run (and email) twice."""
    with pytest.raises(ValueError, match=r"Sun 06:00 is already in the schedule above"):
        compile_rules(
            [
                ScheduleRule(kind="daily", times=["06:00"]),
                ScheduleRule(kind="weekly", times=["06:00"], weekdays=["SUN"]),
            ]
        )
    with pytest.raises(ValueError, match=r"Sun 06:00 is already in the schedule above"):
        compile_rules(
            [
                ScheduleRule(kind="weekly", times=["06:00"], weekdays=["MON", "SUN"]),
                ScheduleRule(kind="weekly", times=["06:00"], weekdays=["SUN"]),
            ]
        )


def test_custom_cron_preserved_alongside_presets():
    raw = ["0 6 * * *", "*/5 9-17 * * MON-FRI"]
    rules = parse_crons(raw)
    assert [r.kind for r in rules] == ["daily", "cron"]
    assert rules[1].crons == ["*/5 9-17 * * MON-FRI"]
    assert compile_rules(rules) == raw
    assert describe(raw) == "Daily at 06:00; Cron: */5 9-17 * * MON-FRI"


def test_a_custom_schedule_keeps_its_place_among_the_others():
    """0.15: rules can be reordered, so a custom one moved up must stay up when reopened."""
    rules = [
        ScheduleRule(kind="cron", crons=["*/5 9-17 * * MON-FRI", "0 12 1 1 *"]),
        ScheduleRule(kind="daily", times=["06:00"]),
        ScheduleRule(kind="cron", crons=["*/30 22 * * FRI"]),
    ]
    crons = compile_rules(rules)
    back = parse_crons(crons)
    assert [(r.kind, r.crons or r.times) for r in back] == [
        ("cron", ["*/5 9-17 * * MON-FRI", "0 12 1 1 *"]),
        ("daily", ["06:00"]),
        ("cron", ["*/30 22 * * FRI"]),
    ]
    assert compile_rules(back) == crons


def test_mixed_signatures_become_separate_rules():
    crons = ["0 6 * * *", "0 7 * * MON", "30 7 * * MON"]
    rules = parse_crons(crons)
    assert [(r.kind, r.times) for r in rules] == [
        ("daily", ["06:00"]),
        ("weekly", ["07:00", "07:30"]),
    ]


def test_invalid_time_rejected():
    with pytest.raises(ValueError):
        compile_rules([ScheduleRule(kind="daily", times=["25:00"])])


def test_rule_needs_a_time_and_weekly_a_weekday():
    with pytest.raises(ValueError, match="at least one run time"):
        compile_rules([ScheduleRule(kind="daily")])
    with pytest.raises(ValueError, match="weekday"):
        compile_rules([ScheduleRule(kind="weekly", times=["06:00"], weekdays=[])])


def test_times_deduped():
    crons = compile_rules([ScheduleRule(kind="daily", times=["06:00", "06:00"])])
    assert crons == ["0 6 * * *"]


def test_friendly_time_phrases():
    from datetime import datetime

    from reportflow.ui.schedule_compile import friendly_time

    now = datetime(2026, 7, 15, 12, 0, 0)  # a Wednesday
    assert friendly_time("2026-07-15T18:00:00", now) == "today 18:00"
    assert friendly_time("2026-07-16T06:00:00", now) == "tomorrow 06:00"
    assert friendly_time("2026-07-20T06:00:00", now) == "Mon 06:00"  # within a week
    assert friendly_time("2026-08-01T06:00:00", now) == "2026-08-01 06:00"
    assert friendly_time(None, now) is None
    assert friendly_time("not-a-date", now) is None
    # Aware timestamps (APScheduler hands those back) don't blow up.
    assert friendly_time("2026-07-15T18:00:00+05:30", now) == "today 18:00"


def test_ago_text_phrases():
    from datetime import datetime

    from reportflow.ui.schedule_compile import ago_text

    now = datetime(2026, 7, 15, 12, 0, 0)
    assert ago_text("2026-07-15T11:59:30", now) == "just now"
    assert ago_text("2026-07-15T11:55:00", now) == "5m ago"
    assert ago_text("2026-07-15T09:00:00", now) == "3h ago"
    assert ago_text("2026-07-14T09:00:00", now) == "27h ago"  # under 2 days stays in hours
    assert ago_text("2026-07-13T09:00:00", now) == "2d ago"
    assert ago_text("2026-07-01T09:00:00", now) == "2026-07-01"
    assert ago_text(None, now) is None
    assert ago_text("not-a-date", now) is None
    assert ago_text("2026-07-16T09:00:00", now) is None  # future -> skip the segment
    # Aware timestamps don't blow up.
    assert ago_text("2026-07-15T11:00:00+05:30", now) == "1h ago"


# -- conflicts shown on the card (0.14: two identical Daily cards were merged silently) ---


def test_two_identical_daily_schedules_are_a_conflict_not_merged():
    from reportflow.ui.schedule_compile import find_conflicts

    rules = [
        ScheduleRule(kind="daily", times=["05:00"]),
        ScheduleRule(kind="weekly", times=["09:00"], weekdays=["SAT", "SUN"]),
        ScheduleRule(kind="daily", times=["05:00"]),
    ]
    [conflict] = find_conflicts(rules)
    assert (conflict.rule, conflict.other) == (2, 0)
    assert conflict.message == "Same as the schedule above (Daily at 05:00) — remove one."
    with pytest.raises(ValueError, match="Same as the schedule above"):
        compile_rules(rules)


def test_each_kind_of_clash_names_the_moment():
    from reportflow.ui.schedule_compile import find_conflicts

    def first(*rules):
        found = find_conflicts(list(rules))
        return found[0].message if found else ""

    daily = ScheduleRule(kind="daily", times=["06:00", "18:00"])
    assert first(daily, ScheduleRule(kind="daily", times=["18:00"])).startswith(
        "18:00 is already in the schedule above (Daily at 06:00, 18:00)"
    )
    assert first(daily, ScheduleRule(kind="monthly", times=["06:00"], month_days=[1])).startswith(
        "day 1 at 06:00"
    )
    assert first(
        ScheduleRule(kind="monthly", times=["07:00"], month_days=[1, 15]),
        ScheduleRule(kind="monthly", times=["07:00"], month_days=[15]),
    ).startswith("day 15 at 07:00")
    assert first(
        ScheduleRule(kind="cron", crons=["0 6 * * MON-FRI"]),
        ScheduleRule(kind="cron", crons=["0  6 * * MON-FRI"]),
    ).startswith("Same as the schedule above")
    # Different times, or weekly vs monthly days that only sometimes meet: fine.
    assert first(daily, ScheduleRule(kind="weekly", times=["07:00"], weekdays=["MON"])) == ""
    assert (
        first(
            ScheduleRule(kind="weekly", times=["06:00"], weekdays=["MON"]),
            ScheduleRule(kind="monthly", times=["06:00"], month_days=[1]),
        )
        == ""
    )


def test_a_repeated_day_in_one_monthly_card_is_not_a_clash():
    from reportflow.ui.schedule_compile import find_conflicts

    assert find_conflicts([ScheduleRule(kind="monthly", times=["06:00"], month_days=[1, 1])]) == []


# -- custom rules (0.17.1) ---


def test_a_custom_rule_is_kept_as_typed_and_refused_when_it_cant_run():
    good = ["0 6 * * 1-5", "0 6 1-7 * MON", "0 6 last * *"]
    assert compile_rules([ScheduleRule(kind="cron", crons=[*good, "  "])]) == good
    with pytest.raises(ValueError, match=r"“0 25 \* \* \*” — the hour \(2nd part\) must be 0-23"):
        compile_rules([ScheduleRule(kind="cron", crons=[*good, "0 25 * * *"])])


def test_the_description_names_the_days_of_weekday_numbers():
    """They moved a day with 0.17.1, and "0-4" alone doesn't tell anybody which days it means."""
    assert describe(["0 6 * * 0-4"]) == "Cron: 0 6 * * 0-4 (Mon, Tue, Wed, Thu, Sun)"
    mixed = ["0 6 1-7 * 1", "0 7 last * *", "0 8 * * MON-FRI/2"]
    assert describe(mixed) == "Cron: 0 6 1-7 * 1 (Mon); 0 7 last * *; 0 8 * * MON-FRI/2"
    assert compile_rules(parse_crons(["0 6 * * 0-4"])) == ["0 6 * * 0-4"]  # only shown


def test_a_page_pasted_by_mistake_lists_only_its_first_problems():
    assert problem_lines(["a", "b"]) == "a\nb"
    lines = problem_lines([str(i) for i in range(2000)]).splitlines()
    assert lines == ["0", "1", "2", "3", "4", "… and 1995 more"]


def test_a_saved_rule_that_cant_run_never_breaks_the_screens():
    odd = ["\u00b2 6 * * *", "0 6 \u00b9 * *", "0 6 " + "9" * 5000 + " * *"]  # int() refuses these
    for cron in ["0 25 * * *", "0 6 ? * MON", "x x x x x", *odd]:
        assert parse_crons([cron])[0].crons == [cron]
        assert describe([cron]) == f"Cron: {cron}"
