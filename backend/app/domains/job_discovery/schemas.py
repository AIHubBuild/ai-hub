"""HTTP request schemas for job discovery administration and scans."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID
import re

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.domains.job_discovery.http_safety import (
    UnsafeUrlError,
    validate_url_syntax,
)

SourceType = Literal["ats_api", "career_page"]
Provider = Literal[
    "greenhouse", "lever", "ashby", "smartrecruiters", "custom"
]
SourceStatus = Literal["pending", "approved", "rejected", "disabled"]

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")


def _https_url(value: str, field_name: str) -> str:
    raw = value.strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        return validate_url_syntax(raw, require_https=True).url
    except UnsafeUrlError as exc:
        raise ValueError(
            f"{field_name} must be a public https URL without credentials."
        ) from exc


def _optional_https_url(value: str | None, field_name: str) -> str | None:
    if value is None or not value.strip():
        return None
    return _https_url(value, field_name)


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class CompanyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    website: str | None = Field(default=None, max_length=500)
    industry: str | None = Field(default=None, max_length=200)
    headquarters: str | None = Field(default=None, max_length=200)
    country_code: str | None = Field(default=None, min_length=2, max_length=2)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 2:
            raise ValueError("name must be at least 2 characters.")
        return stripped

    @field_validator("website")
    @classmethod
    def website_valid(cls, value: str | None) -> str | None:
        return _optional_https_url(value, "website")

    @field_validator("industry", "headquarters")
    @classmethod
    def optional_text(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("country_code")
    @classmethod
    def country_code_valid(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        code = value.strip().upper()
        if not _COUNTRY_RE.fullmatch(code):
            raise ValueError("country_code must be a two-letter code.")
        return code


class CompanyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=200)
    website: str | None = Field(default=None, max_length=500)
    industry: str | None = Field(default=None, max_length=200)
    headquarters: str | None = Field(default=None, max_length=200)
    country_code: str | None = Field(
        default=None, min_length=2, max_length=2
    )
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if len(stripped) < 2:
            raise ValueError("name must be at least 2 characters.")
        return stripped

    @field_validator("website")
    @classmethod
    def website_valid(cls, value: str | None) -> str | None:
        return _optional_https_url(value, "website")

    @field_validator("industry", "headquarters")
    @classmethod
    def optional_text(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("country_code")
    @classmethod
    def country_code_valid(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        code = value.strip().upper()
        if not _COUNTRY_RE.fullmatch(code):
            raise ValueError("country_code must be a two-letter code.")
        return code

    @model_validator(mode="after")
    def at_least_one_field(self) -> "CompanyUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        return self


class CareerSourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: SourceType
    provider: Provider
    identifier: str = Field(min_length=1, max_length=200)
    region: str = Field(default="global", min_length=1, max_length=16)
    base_url: str | None = Field(default=None, max_length=500)
    display_name: str | None = Field(default=None, max_length=200)
    terms_reviewed: bool = False
    robots_reviewed: bool = False
    terms_reference: str | None = Field(default=None, max_length=1000)
    access_restrictions: str | None = Field(default=None, max_length=5000)
    config: dict[str, Any] | None = None

    @field_validator("identifier")
    @classmethod
    def identifier_valid(cls, value: str) -> str:
        stripped = value.strip()
        if not _IDENTIFIER_RE.fullmatch(stripped):
            raise ValueError(
                "identifier must contain only letters, digits, '.', '_' "
                "or '-', and must start with a letter or digit."
            )
        return stripped

    @field_validator("region")
    @classmethod
    def region_valid(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("base_url")
    @classmethod
    def base_url_valid(cls, value: str | None) -> str | None:
        return _optional_https_url(value, "base_url")

    @field_validator("display_name", "terms_reference", "access_restrictions")
    @classmethod
    def optional_text(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def provider_type_compatible(self) -> "CareerSourceCreate":
        if self.source_type == "ats_api" and self.provider == "custom":
            raise ValueError("ats_api sources require a supported ATS provider.")
        if self.source_type == "career_page" and self.provider != "custom":
            raise ValueError("career_page sources require provider='custom'.")
        if self.source_type == "career_page" and not self.base_url:
            raise ValueError("career_page sources require base_url.")
        return self


class CareerSourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: SourceType | None = None
    provider: Provider | None = None
    identifier: str | None = Field(default=None, min_length=1, max_length=200)
    region: str | None = Field(default=None, min_length=1, max_length=16)
    base_url: str | None = Field(default=None, max_length=500)
    display_name: str | None = Field(default=None, max_length=200)
    terms_reviewed: bool | None = None
    robots_reviewed: bool | None = None
    terms_reference: str | None = Field(default=None, max_length=1000)
    access_restrictions: str | None = Field(default=None, max_length=5000)
    config: dict[str, Any] | None = None

    @field_validator("identifier")
    @classmethod
    def identifier_valid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not _IDENTIFIER_RE.fullmatch(stripped):
            raise ValueError("identifier contains unsupported characters.")
        return stripped

    @field_validator("region")
    @classmethod
    def region_valid(cls, value: str | None) -> str | None:
        return None if value is None else value.strip().lower()

    @field_validator("base_url")
    @classmethod
    def base_url_valid(cls, value: str | None) -> str | None:
        return _optional_https_url(value, "base_url")

    @field_validator("display_name", "terms_reference", "access_restrictions")
    @classmethod
    def optional_text(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def at_least_one_field(self) -> "CareerSourceUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        return self


class SourceApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_notes: str | None = Field(default=None, max_length=1000)


class SourceRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 3:
            raise ValueError("reason must be at least 3 characters.")
        return stripped


class SourceDisableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 3:
            raise ValueError("reason must be at least 3 characters.")
        return stripped


class ScanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: UUID | None = None
    career_source_id: UUID | None = None

    @model_validator(mode="after")
    def at_most_one_scope(self) -> "ScanCreate":
        if self.company_id is not None and self.career_source_id is not None:
            raise ValueError(
                "Provide either company_id or career_source_id, not both."
            )
        return self


class JobMatchRequest(BaseModel):
    """Request body for matching a user-owned CV to an active job."""

    model_config = ConfigDict(extra="forbid")

    resume_id: UUID
    style_notes: str | None = Field(default=None, max_length=500)

    @field_validator("style_notes")
    @classmethod
    def style_notes_blank_to_none(cls, value: str | None) -> str | None:
        return _blank_to_none(value)
