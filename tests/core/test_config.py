from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from reportflow.core.config import (
    AppConfig,
    JobConfig,
    Recipients,
    load_config,
    save_config,
)
from reportflow.core.config.defaults import default_config
from reportflow.core.config.loader import ConfigError


def _sample_job(**overrides) -> JobConfig:
    base = dict(
        name="daily_sales",
        input_excel_path="C:/Templates/daily_sales.xlsx",
        output_dir="C:/Reports/daily_sales",
        output_name="{job}_{date}",
        sheet_names=["Summary", "Detail"],
        schedule_crons=["0 6 * * 1-5", "0 18 * * 1-5"],
        prod=Recipients(to=["managers@corp.example.com"], cc=["ops@corp.example.com"]),
        test=Recipients(to=["dev-team@corp.example.com"]),
    )
    base.update(overrides)
    return JobConfig(**{k: v for k, v in base.items() if v is not None})


def test_config_round_trips_through_toml():
    cfg = default_config()
    cfg.jobs.append(_sample_job())

    save_config(cfg)
    loaded = load_config()

    assert loaded == cfg
    assert loaded.jobs[0].prod.to == ["managers@corp.example.com"]
    assert loaded.jobs[0].prod.cc == ["ops@corp.example.com"]
    assert loaded.jobs[0].prod.bcc == []


def test_optional_fields_are_omitted_from_file(tmp_path):
    cfg = default_config()
    cfg.jobs.append(_sample_job())
    path = save_config(cfg)

    text = path.read_text(encoding="utf-8")
    # bcc was never set -> should not appear; cc was set -> should appear.
    assert "bcc" not in text
    assert "cc" in text


def test_load_missing_file_raises():
    with pytest.raises(ConfigError):
        load_config()


def test_duplicate_job_names_rejected():
    with pytest.raises(ValidationError):
        AppConfig(job=[_sample_job(), _sample_job()])


def test_empty_to_rejected():
    with pytest.raises(ValidationError):
        Recipients(to=[])


def test_output_dir_and_name_are_optional():
    job = _sample_job(output_dir=None, output_name=None)
    assert job.output_dir is None
    assert job.output_name is None


def test_bad_cron_rejected():
    with pytest.raises(ValidationError):
        _sample_job(schedule_crons=["not a cron"])


def test_blank_cron_entries_dropped():
    job = _sample_job(schedule_crons=["0 6 * * *", "  ", ""])
    assert job.schedule_crons == ["0 6 * * *"]


def test_post_refresh_wait_defaults_to_ten_and_round_trips():
    assert _sample_job().post_refresh_wait_seconds == 10  # proven field recipe default

    cfg = default_config()
    cfg.jobs.append(_sample_job(post_refresh_wait_seconds=90))
    save_config(cfg)
    assert load_config().jobs[0].post_refresh_wait_seconds == 90

    with pytest.raises(ValidationError):
        _sample_job(post_refresh_wait_seconds=-5)


def test_new_output_safety_options_default_and_round_trip():
    job = _sample_job()
    assert job.fail_if_sheet_empty is True
    assert job.workbooks[0].unselected_sheets == "remove"
    assert job.blank_out_values == []

    cfg = default_config()
    cfg.jobs.append(
        _sample_job(
            fail_if_sheet_empty=False,
            keep_only_selected_sheets=False,  # legacy key -> unselected "keep"
            blank_out_values=["Tag not found", "#REF!"],
        )
    )
    save_config(cfg)
    loaded = load_config().jobs[0]
    assert loaded.fail_if_sheet_empty is False
    assert loaded.workbooks[0].unselected_sheets == "keep"
    assert loaded.blank_out_values == ["Tag not found", "#REF!"]


def test_error_and_unselected_mode_defaults_and_round_trip():
    job = _sample_job()
    assert job.fail_if_sheet_has_errors is False  # deliver by default; strict is opt-in

    cfg = default_config()
    cfg.jobs.append(_sample_job(fail_if_sheet_has_errors=True, unselected_sheets_mode="hide"))
    save_config(cfg)
    loaded = load_config().jobs[0]
    assert loaded.fail_if_sheet_has_errors is True
    assert loaded.workbooks[0].unselected_sheets == "hide"


def test_legacy_single_workbook_job_migrates():
    """A pre-0.11 job (one input file, job-wide PDF switch) loads as one workbook with the
    same behaviour, and is written back in the new shape."""
    legacy = {
        "name": "old",
        "input_excel_path": "C:/t.xlsx",
        "sheet_names": ["Summary", "Detail"],
        "generate_pdf": False,
        "keep_only_selected_sheets": True,
        "unselected_sheets_mode": "hide",
        "send_report_email": True,
        "prod": {"to": ["boss@corp.example.com"]},
        "test": {"to": ["dev@corp.example.com"]},
    }
    job = JobConfig.model_validate(legacy)
    assert "input_excel_path" in legacy  # the caller's dict is not mutated
    [wb] = job.workbooks
    assert wb.input_excel_path == Path("C:/t.xlsx")
    assert [(s.name, s.pdf, s.hidden) for s in wb.sheets] == [
        ("Summary", False, False),
        ("Detail", False, False),
    ]
    assert wb.unselected_sheets == "hide"
    assert job.stage == "live"  # the 0.8 migration still applies alongside
    assert job.sheet_names == ["Summary", "Detail"]

    dumped = job.model_dump(mode="json")
    assert "input_excel_path" not in dumped and "sheet_names" not in dumped
    assert JobConfig.model_validate(dumped) == job


def test_per_sheet_options_and_visibility_rule():
    workbook = {
        "input_excel_path": "C:/t.xlsx",
        "sheets": [{"name": "Summary", "pdf": True}, {"name": "Raw", "pdf": False, "hidden": True}],
    }
    job = _sample_job(input_excel_path=None, sheet_names=None, workbooks=[workbook])
    assert [(s.pdf, s.hidden) for s in job.workbooks[0].sheets] == [(True, False), (False, True)]

    all_hidden = {**workbook, "sheets": [{"name": "Raw", "hidden": True}]}
    with pytest.raises(ValidationError, match="must stay visible"):
        _sample_job(input_excel_path=None, sheet_names=None, workbooks=[all_hidden])


def test_same_workbook_twice_is_rejected():
    workbook = {"input_excel_path": "C:/t.xlsx", "sheets": [{"name": "Summary"}]}
    with pytest.raises(ValidationError, match="added twice"):
        _sample_job(input_excel_path=None, sheet_names=None, workbooks=[workbook, workbook])


def test_attachment_defaults_and_pdf_only_config_round_trip():
    from reportflow.core.config.models import WorkbookConfig

    legacy = _sample_job()
    assert legacy.require_pi_datalink is False
    assert all(s.excel for s in legacy.workbooks[0].sheets)
    assert legacy.workbooks[0].pdf_mode == "separate"
    pdf_only = WorkbookConfig(
        input_excel_path="C:/t.xlsx",
        sheets=[{"name": "Report", "excel": False, "pdf": True, "hidden": True}],
        pdf_mode="combined",
    )
    assert WorkbookConfig.model_validate_json(pdf_only.model_dump_json()) == pdf_only
    with pytest.raises(ValidationError, match="must stay visible"):
        WorkbookConfig(
            input_excel_path="C:/t.xlsx",
            sheets=[{"name": "PDF only", "excel": False}, {"name": "Excel", "hidden": True}],
        )


def test_stage_defaults_to_testing_and_round_trips():
    assert _sample_job().stage == "testing"  # new jobs verify internally first

    cfg = default_config()
    cfg.jobs.append(_sample_job(stage="live"))
    save_config(cfg)
    assert load_config().jobs[0].stage == "live"

    with pytest.raises(ValidationError):
        _sample_job(stage="production")  # only testing|live


def test_legacy_send_report_email_migrates_to_stage():
    # Pre-0.8 configs stored send_report_email; True meant "emails production" -> live.
    assert _sample_job(send_report_email=True).stage == "live"
    assert _sample_job(send_report_email=False).stage == "testing"
    # An explicit stage wins over the legacy flag, and the flag is never persisted.
    job = _sample_job(send_report_email=True, stage="testing")
    assert job.stage == "testing"
    assert "send_report_email" not in job.model_dump()


def test_debug_logging_setting_round_trips():
    cfg = default_config()
    assert cfg.app.debug_logging is False
    cfg.app.debug_logging = True
    save_config(cfg)
    assert load_config().app.debug_logging is True


def test_pi_datalink_auto_fix_is_off_by_default_and_round_trips():
    cfg = default_config()
    assert cfg.app.auto_fix_pi_datalink is False
    cfg.app.auto_fix_pi_datalink = True
    save_config(cfg)
    assert load_config().app.auto_fix_pi_datalink is True


def test_job_lookup_is_case_insensitive():
    cfg = default_config()
    cfg.jobs.append(_sample_job())
    assert cfg.job("DAILY_SALES") is not None
    assert cfg.job("nope") is None


def test_all_addresses_dedupes():
    r = Recipients(
        to=["a@x.com", "b@x.com"],
        cc=["a@x.com"],
        bcc=["c@x.com"],
    )
    assert r.all_addresses() == ["a@x.com", "b@x.com", "c@x.com"]


def test_update_check_on_startup_is_off_by_default():
    from reportflow.core.config.models import UiSettings

    assert UiSettings().check_updates_on_startup is False


# -- a file changed by hand (0.17.1): whatever is wrong with it is a ConfigError with a plain reason


def _written(tmp_path, content: str | bytes) -> Path:
    path = tmp_path / "by hand.toml"
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return path


def _good_text(tmp_path, **job) -> str:
    cfg = default_config()
    cfg.jobs.append(_sample_job(**job))
    return save_config(cfg, tmp_path / "good.toml").read_text(encoding="utf-8")


def test_a_file_with_a_byte_order_mark_loads(tmp_path):
    # Notepad on older servers writes one in front of UTF-8 text.
    text = _good_text(tmp_path, name="Énergie – été")
    assert load_config(_written(tmp_path, "\ufeff" + text)).jobs[0].name == "Énergie – été"


@pytest.mark.parametrize("encoding", ["utf-16", "cp1252"])  # PowerShell 5.1: Out-File, Set-Content
def test_another_encoding_says_save_it_as_utf_8(tmp_path, encoding):
    text = _good_text(tmp_path, name="Énergie – été")
    with pytest.raises(ConfigError, match="save it as UTF-8") as error:
        load_config(_written(tmp_path, text.encode(encoding)))
    assert "isn't saved as UTF-8. Open it in Notepad" in error.value.reason


@pytest.mark.parametrize(
    "content",
    [b"", b"\r\n  \r\n", b"\xef\xbb\xbf", b"\0" * 900],
    ids=["empty", "blank lines", "byte order mark only", "zeros"],
)
def test_a_blank_file_is_damaged_not_a_file_without_jobs(tmp_path, content):
    with pytest.raises(ConfigError) as error:
        load_config(_written(tmp_path, content))
    assert error.value.reason == "There is no text in the file: it is empty or damaged."
    assert not error.value.locked


@pytest.mark.parametrize(
    ("line", "said"),
    [
        (r'x = "C:\Reports"', "on line 2: in a path, write every \\ twice"),
        (r'x = "C:\Users\me"', "on line 2: in a path, write every \\ twice"),
        ('x = "C:/Reports', "on line 2: a closing quote is missing"),
        ('x = "C:/Reports\\"', "on line 2: a closing quote is missing, or there is a \\"),
        ("x = 'C:/Reports", "in the file: a closing quote is missing"),
        ("x = “C:/Reports”", 'on line 2: text needs straight quotes (")'),
        ("x = True", "on line 2: text needs straight quotes"),
        ('x = ["a" "b"]', "on line 2: a comma or a closing bracket is missing"),
        ("x 1", "on line 2: this is not a setting"),
        ("[app]\nx = 1\n[app]", "on line 4: this setting or section is there twice"),
        ('x = "a" b', "on line 2: something after the value"),
        ("x =", "on line 2: the value after = is missing."),
        ('x = ["a",, "b"]', "on line 2: there is a comma too many."),
        ('x = [\n  "a",\n  b@corp.example.com,\n]', "on line 4: text needs straight quotes"),
        # Neither is a TOMLDecodeError; the first one kept the service from starting.
        pytest.param("x = " + "1" * 4301, "in the file: a number is far too long.", id="digits"),
        pytest.param("x = " + "[" * 5000, "far too many brackets inside each other", id="nested"),
    ],
)
def test_the_usual_slips_name_the_line_and_what_to_change(tmp_path, line, said):
    with pytest.raises(ConfigError, match="could not parse") as error:
        load_config(_written(tmp_path, f"config_version = 1\n{line}\ny = 1\n"))
    assert said in error.value.reason


def test_a_forgotten_closing_bracket_is_not_blamed_on_the_next_setting(tmp_path):
    """Every list is written over several lines, so losing its ``]`` is an easy slip. The parser
    stops at the line below, which is right, and only says "Invalid value"."""
    lines = _good_text(tmp_path).splitlines()
    brackets = [i for i, line in enumerate(lines) if line == "]"]
    assert len(brackets) >= 5
    for i in brackets:
        with pytest.raises(ConfigError, match="could not parse") as error:
            load_config(_written(tmp_path, "\n".join(lines[:i] + lines[i + 1 :]) + "\n"))
        below = next((n for n, line in enumerate(lines[i + 1 :], start=i + 1) if line), None)
        assert error.value.reason == (
            f"There is a mistake just above line {below}: the list there has no closing bracket ]."
            if below
            else "There is a mistake at the end of the file: a closing bracket ] or a value is "
            "missing."
        )


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ('stage = "testing"', 'stage = "test"', "“stage” in job “daily_sales” isn't right"),
        ('"0 18 * * 1-5"', '"6 pm"', "“schedule_crons” in job “daily_sales” isn't right"),
        ('"ops@corp.example.com"', '"ops"', "“prod.cc” in job “daily_sales” isn't right"),
        ('"ops@corp.example.com"', '{ group = "Ops" }', "uses email group 'Ops'"),
        ('name = "daily_sales"\n', "", "“name” is missing in job number 1."),
        ("log_retention_days = 30", 'log_retention_days = "x"', "“log_retention_days” in [app]"),
        ("[app]", "sheets = 1\n[app]", "doesn't know: “sheets”. Check its spelling."),
    ],
)
def test_a_setting_that_does_not_fit_is_named_with_its_job(tmp_path, old, new, said):
    text = _good_text(tmp_path)
    assert old in text
    with pytest.raises(ConfigError, match="invalid configuration") as error:
        load_config(_written(tmp_path, text.replace(old, new, 1)))
    assert said in error.value.reason


def test_the_file_of_a_newer_version_says_so_and_never_repeats_what_was_typed(tmp_path):
    text = _good_text(tmp_path).replace("[smtp]", '[smtp]\npassword = "hunter2"\nteams = 1', 1)
    with pytest.raises(ConfigError) as error:
        load_config(_written(tmp_path, text))
    reason = error.value.reason
    assert "doesn't know: “password” in [smtp]" in reason and "(1 more like this.)" in reason
    assert "If a newer version saved the file, install that version again." in reason
    assert "hunter2" not in reason + str(error.value)


def test_a_value_of_the_wrong_kind_is_a_config_error_too(tmp_path):
    # The groups list is read by a validator that ran into a TypeError with a number.
    text = _good_text(tmp_path).replace("[job.prod]\n", "[job.prod]\nto_groups = 5\n", 1)
    with pytest.raises(ConfigError, match="invalid configuration") as error:
        load_config(_written(tmp_path, text))
    assert "wrong kind of value" in error.value.reason


def test_a_file_that_cannot_be_opened_is_told_from_a_damaged_one(tmp_path):
    with pytest.raises(ConfigError) as error:
        load_config(tmp_path)  # a folder: Windows refuses it like a file locked by a program
    assert error.value.locked and "Another program has the file open" in error.value.reason
    with pytest.raises(ConfigError, match="not found") as error:
        load_config(tmp_path / "gone.toml")
    assert not error.value.locked and error.value.reason == "The file isn't there. Put it back."


def test_a_hand_written_file_needs_no_version_number(tmp_path):
    text = _good_text(tmp_path).replace("config_version = 1\n", "")
    assert load_config(_written(tmp_path, text)).jobs[0].name == "daily_sales"
