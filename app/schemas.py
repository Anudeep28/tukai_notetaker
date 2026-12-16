"""Pydantic request models for the web API (Sprint 1)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Kind = Literal["thought", "idea", "task", "event", "decision", "question", "reference"]
TaskStatus = Literal["open", "done"]
DatePrecision = Literal["none", "day", "time"]

_LIST_FIELDS = ("topics", "people", "projects", "decisions", "facts", "questions")


class LoginRequest(BaseModel):
    password: str = Field(max_length=512)


class TextIngestRequest(BaseModel):
    text: str = Field(max_length=20_000)

    @field_validator("text")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("text must not be empty")
        return v


class NoteUpdate(BaseModel):
    """Editable note fields. All optional; at least one must be supplied."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=5000)
    kind: Kind | None = None
    importance: int | None = Field(default=None, ge=0, le=3)
    topics: list[str] | None = None
    people: list[str] | None = None
    projects: list[str] | None = None
    decisions: list[str] | None = None
    facts: list[str] | None = None
    questions: list[str] | None = None

    @field_validator("title", "summary")
    @classmethod
    def _strip_text(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator(*_LIST_FIELDS)
    @classmethod
    def _clean_list(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        out: list[str] = []
        for item in v:
            s = str(item).strip()
            if s:
                out.append(s[:100])
        if len(out) > 20:
            raise ValueError("at most 20 entries are allowed")
        return out

    @model_validator(mode="after")
    def _validate_patch(self) -> "NoteUpdate":
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} must not be null")
        return self


class TaskUpdate(BaseModel):
    """Editable task fields. `dueUtc` may be explicitly null to clear the date."""

    model_config = ConfigDict(extra="forbid")

    status: TaskStatus | None = None
    title: str | None = Field(default=None, max_length=300)
    dueUtc: datetime | None = None
    datePrecision: DatePrecision | None = None
    originalTimeText: str | None = Field(default=None, max_length=100)

    @field_validator("title")
    @classmethod
    def _title_non_empty(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("originalTimeText")
    @classmethod
    def _original_time(cls, v: str | None) -> str | None:
        return v.strip() if v is not None else None

    @field_validator("dueUtc")
    @classmethod
    def _normalise_due(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return None
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc)

    @model_validator(mode="after")
    def _validate_patch(self) -> "TaskUpdate":
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        for field in ("status", "title", "datePrecision", "originalTimeText"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} must not be null")
        return self
