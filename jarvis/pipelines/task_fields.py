"""Structured task fields shared by action items and architecture tasks."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from pydantic import BaseModel, field_validator

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _iso_date_or_none(value: Any) -> str | None:
    """Keep only a real `YYYY-MM-DD`; anything else is dropped, not fatal."""
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value.strip()):
        return None
    try:
        date.fromisoformat(value.strip())
    except ValueError:
        return None
    return value.strip()


def _effort_or_none(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() in ("quick", "normal") else None


def _str_or_none(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


class _TaskFields(BaseModel):
    """Fields shared by action items and architecture tasks (all optional,
    invalid values become None so one bad field never sinks the summary)."""

    owed_to: str | None = None
    due_date: str | None = None
    effort: str | None = None
    initiative: str | None = None

    @field_validator("due_date", mode="before")
    @classmethod
    def _check_due_date(cls, v: Any) -> str | None:
        return _iso_date_or_none(v)

    @field_validator("effort", mode="before")
    @classmethod
    def _check_effort(cls, v: Any) -> str | None:
        return _effort_or_none(v)

    @field_validator("owed_to", "initiative", mode="before")
    @classmethod
    def _check_text(cls, v: Any) -> str | None:
        return _str_or_none(v)
