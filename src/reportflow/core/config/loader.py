"""Load and atomically save the ReportFlow TOML configuration.

* Read with stdlib ``tomllib`` (Python 3.11+); write with ``tomli_w``.
* Saves are atomic (temp file in the same directory + ``os.replace``) so a crash mid-write
  can never leave a truncated config.
* Optional fields that are ``None`` are omitted from the file entirely.
* People repair this file by hand, so whatever is wrong with it ends as a
  :class:`ConfigError` that also says it in plain words — never as a service that won't start.
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

import tomli_w
from pydantic import ValidationError

from reportflow.core import paths
from reportflow.core.config.models import AppConfig


class ConfigError(Exception):
    """Raised when configuration cannot be read, parsed, or validated.

    The message is for the log; ``reason`` says the same to the user in plain sentences.
    ``locked``: the file couldn't even be opened, which may pass by itself."""

    def __init__(self, message: str, *, reason: str = "", locked: bool = False) -> None:
        super().__init__(message)
        self.reason = reason or message
        self.locked = locked


# The usual slips of editing the file by hand: tomllib's words -> what to change on the line.
_SLIPS = (
    (r"Unescaped|Invalid hex value", r'in a path, write every \ twice ("C:\\Reports")'),
    (
        r"(Illegal|invalid) character '\\n'|Unterminated string|Expected \"'\"",
        r"a closing quote is missing, or there is a \ right before it",
    ),
    (r"Cannot overwrite|twice|Duplicate|Cannot mutate", "this setting or section is there twice"),
    (r"Unclosed|Expected '\]", "a comma or a closing bracket is missing there or just above"),
    (r"Invalid value", 'text needs straight quotes ("), and yes or no is written true or false'),
    (r"Expected newline", "something after the value doesn't belong there"),
    (r"Expected '='|Invalid statement|Invalid initial", "this is not a setting (name = value)"),
    (r"Exceeds the limit", "a number is far too long"),
    (r"recursion", "there are far too many brackets inside each other"),
)


def _prune_empty(obj: Any) -> Any:
    """Recursively drop unset optional values (None, "", [], {}) so they can be omitted
    from the TOML. Meaningful falsy values (``False``, ``0``) are preserved."""
    if isinstance(obj, dict):
        pruned = {k: _prune_empty(v) for k, v in obj.items()}
        return {k: v for k, v in pruned.items() if not _is_empty(v)}
    if isinstance(obj, list):
        return [_prune_empty(v) for v in obj]
    return obj


def _is_empty(value: object) -> bool:
    return value is None or value == "" or value == [] or value == {}


def load_config(path: Path | None = None) -> AppConfig:
    """Read and validate the config. Raises :class:`ConfigError` on any problem."""
    cfg_path = path or paths.config_file()
    text = _read_text(cfg_path)
    try:
        raw = tomllib.loads(text)
    except (ValueError, RecursionError) as exc:  # a plain ValueError: a number of 4301 digits
        raise ConfigError(
            f"could not parse {cfg_path}: {exc}", reason=_slip(str(exc), text)
        ) from exc
    try:
        return AppConfig.model_validate(raw)
    except ValidationError as exc:
        # Without the values: somebody may have typed a password into the file.
        errors = exc.errors(include_url=False, include_input=False, include_context=False)
        lines = [f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}" for e in errors]
        raise ConfigError(
            f"invalid configuration in {cfg_path}:\n" + "\n".join(lines),
            reason=_misfit(raw, errors),
        ) from exc
    except Exception as exc:  # noqa: BLE001 — e.g. a number where a list of groups belongs
        raise ConfigError(
            f"invalid configuration in {cfg_path}: {exc!r}",
            reason="A setting in the file has the wrong kind of value.",
        ) from exc


def _read_text(cfg_path: Path) -> str:
    try:
        data = cfg_path.read_bytes()
    except FileNotFoundError as exc:
        raise ConfigError(
            f"configuration file not found: {cfg_path}", reason="The file isn't there. Put it back."
        ) from exc
    except OSError as exc:
        raise ConfigError(
            f"could not open {cfg_path}: {exc}",
            reason="Another program has the file open, or the ReportFlow service isn't allowed "
            "to read it.",
            locked=True,
        ) from exc
    try:
        text = data.decode("utf-8-sig")  # Notepad on older servers puts a mark (BOM) in front
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"could not parse {cfg_path}: it isn't UTF-8 text, save it as UTF-8 ({exc})",
            reason="The file isn't saved as UTF-8. Open it in Notepad and save it as UTF-8 "
            "(File → Save as → Encoding).",
        ) from exc
    if not text.strip("\0 \t\r\n"):
        # Never "no jobs": the next save would then make that true. (A power cut can leave a
        # file of zeros; an editor empties the file for a moment while it saves.)
        raise ConfigError(
            f"could not parse {cfg_path}: there is no text in it ({len(data)} bytes)",
            reason="There is no text in the file: it is empty or damaged.",
        )
    return text


def _slip(error: str, text: str) -> str:
    """A tomllib error as a sentence: which line of ``text``, and what to change there."""
    at = re.search(
        r" \(at (?:line (?P<line>\d+), column (?P<column>\d+)|end of document)\)$", error
    )
    what = error[: at.start()] if at else error
    # "At end of document" only says where it was noticed, not where it is.
    place = f"on line {at.group('line')}" if at and at.group("line") else "in the file"
    slip = next((said for pattern, said in _SLIPS if re.search(pattern, what)), what)
    if at and what == "Invalid value":
        place, slip = _no_value(at, text) or (place, slip)
    return f"There is a mistake {place}: {slip}."


def _no_value(at: re.Match[str], text: str) -> tuple[str, str] | None:
    """(place, slip) when it isn't the value itself that is wrong. tomllib only says that none
    starts there, and the line it names can be right: a list without its closing bracket
    (ReportFlow writes every list over several lines) is noticed at the next setting or section."""
    if not at["line"]:
        return "at the end of the file", "a closing bracket ] or a value is missing"
    line = text.replace("\r\n", "\n").split("\n")[int(at["line"]) - 1]
    column = int(at["column"]) - 1
    if "=" not in line[:column] and re.match(r"\s*(\[|[\w.\"'-]+\s*=)", line):
        return f"just above line {at['line']}", "the list there has no closing bracket ]"
    if line.startswith(",", column):
        return f"on line {at['line']}", "there is a comma too many"
    if not line[column:].split("#")[0].strip():
        return f"on line {at['line']}", "the value after = is missing"
    return None


def _misfit(raw: dict[str, Any], errors: list[Any]) -> str:
    """The first setting that doesn't fit, as a sentence that names it and its job or section."""
    first = errors[0]
    message = str(first["msg"]).removeprefix("Value error, ").rstrip(".")
    if not first["loc"]:
        said = f"The file has a mistake: {message}."  # this one names the job itself
    else:
        name, where = _where(raw, first["loc"])
        if first["type"] == "extra_forbidden":
            said = (
                f"The file has a setting this version of ReportFlow doesn't know: “{name}”{where}. "
                "Check its spelling. If a newer version saved the file, install that version again."
            )
        elif first["type"] == "missing":
            said = f"“{name}” is missing{where}."
        else:
            said = f"“{name}”{where} isn't right: {message}."
    more = len(errors) - 1
    return f"{said} ({more} more like this.)" if more else said


def _where(raw: dict[str, Any], loc: tuple[int | str, ...]) -> tuple[str, str]:
    """(the setting, where it is) for a pydantic error location:
    ``("job", 0, "prod", "to", 1, "address")`` -> ``("prod.to", " in job “Daily sales”")``."""
    names = [
        part
        for before, part in zip(("", *loc), loc, strict=False)
        # Right after a list position these two only say which kind of recipient it was.
        if isinstance(part, str) and not (isinstance(before, int) and part in ("address", "group"))
    ]
    section, name = names[0], ".".join(names[1:])
    if section == "job" and len(loc) > 1:
        number = int(loc[1])
        job = raw["job"][number]
        title = job.get("name") if isinstance(job, dict) else None
        return name or section, f" in job “{title}”" if title else f" in job number {number + 1}"
    return (name, f" in [{section}]") if name else (section, "")


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    """Atomically write ``config`` to disk and return the path written."""
    cfg_path = path or paths.config_file()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    data = config.model_dump(mode="json", by_alias=True, exclude_none=True)
    payload = tomli_w.dumps(_prune_empty(data))

    tmp = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, cfg_path)
    return cfg_path
