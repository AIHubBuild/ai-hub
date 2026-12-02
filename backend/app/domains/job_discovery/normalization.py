"""Normalise untrusted external postings into safe plain-text records.

External job descriptions are data, never instructions or executable
content. HTML is stripped with a conservative standard-library parser,
scripts/styles are discarded, control characters are removed, and every
field is length-bounded before persistence.
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
import unicodedata

from app.domains.job_discovery.connectors.base import NormalizedJobPosting
from app.domains.job_discovery.http_safety import (
    UnsafeUrlError,
    validate_url_syntax,
)

_SPACE_RE = re.compile(r"[ \t\f\v]+")
_NEWLINE_RE = re.compile(r"\n{3,}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_WORKPLACE_TYPES = {"onsite", "hybrid", "remote", "unknown"}
_BLOCK_TAGS = {
    "address",
    "article",
    "br",
    "div",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "li",
    "ol",
    "p",
    "section",
    "table",
    "tr",
    "ul",
}


class InvalidJobPostingError(ValueError):
    """A posting is missing required fields or contains unsafe values."""

    def __init__(self, code: str, message: str = "Invalid job posting."):
        super().__init__(message)
        self.code = code


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs):
        lowered = tag.lower()
        if lowered in {"script", "style", "template", "noscript"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if lowered in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str):
        lowered = tag.lower()
        if lowered in {"script", "style", "template", "noscript"}:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if lowered in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str):
        if not self._skip_depth:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def normalize_text(
    value: str | None,
    max_chars: int,
    *,
    preserve_newlines: bool = True,
) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_RE.sub("", text)
    if preserve_newlines:
        text = _SPACE_RE.sub(" ", text)
        text = _NEWLINE_RE.sub("\n\n", text)
        return text.strip()[:max_chars].strip()
    text = re.sub(r"\s+", " ", text)
    return text.strip()[:max_chars].strip()


def plain_text_from_html(value: str | None, max_chars: int) -> tuple[str, bool]:
    """Return (plain text, truncated) and never interpret the input."""
    if value is None:
        return "", False
    raw = str(value)
    parse_cap = max(max_chars * 4, 1000)
    parser = _TextExtractor()
    try:
        parser.feed(raw[:parse_cap])
        parser.close()
    except Exception:
        # Malformed HTML still yields whatever text was collected. The
        # input is untrusted data and must never abort a whole scan.
        pass
    text = normalize_text(parser.text(), max_chars)
    truncated = len(raw) > parse_cap or len(parser.text()) > max_chars
    return text, truncated


def normalize_country_code(value: str | None) -> str | None:
    if value is None:
        return None
    code = normalize_text(value, 8, preserve_newlines=False).upper()
    if len(code) != 2 or not _COUNTRY_RE.fullmatch(code):
        return None
    return code


def normalize_workplace_type(value: str | None) -> str:
    lowered = normalize_text(value, 32, preserve_newlines=False).lower()
    return lowered if lowered in _WORKPLACE_TYPES else "unknown"


def normalize_url(value: str | None) -> str | None:
    if value is None or not str(value).strip():
        return None
    try:
        return validate_url_syntax(str(value), require_https=True).url
    except UnsafeUrlError:
        return None


def normalize_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _bounded_metadata(value: dict | None) -> dict | None:
    if not isinstance(value, dict):
        return None
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return None
    if len(encoded) > 10000:
        return None
    return value


def build_normalized_posting(
    *,
    external_posting_id: str,
    title: str,
    description: str | None,
    source_url: str,
    apply_url: str | None = None,
    location_text: str | None = None,
    city: str | None = None,
    region: str | None = None,
    country_code: str | None = None,
    workplace_type: str | None = None,
    employment_type: str | None = None,
    department: str | None = None,
    salary_text: str | None = None,
    posted_at: datetime | None = None,
    expires_at: datetime | None = None,
    provider_metadata: dict | None = None,
    max_description_chars: int = 20000,
) -> NormalizedJobPosting:
    external_id = normalize_text(
        external_posting_id, 255, preserve_newlines=False
    )
    clean_title = normalize_text(title, 300, preserve_newlines=False)
    clean_source = normalize_url(source_url)
    if not external_id:
        raise InvalidJobPostingError("missing_external_id")
    if not clean_title:
        raise InvalidJobPostingError("missing_title")
    if not clean_source:
        raise InvalidJobPostingError("invalid_source_url")

    description_text, truncated = plain_text_from_html(
        description, max_description_chars
    )
    return NormalizedJobPosting(
        external_posting_id=external_id,
        title=clean_title,
        description=description_text,
        source_url=clean_source,
        apply_url=normalize_url(apply_url),
        location_text=normalize_text(
            location_text, 300, preserve_newlines=False
        )
        or None,
        city=normalize_text(city, 200, preserve_newlines=False) or None,
        region=normalize_text(region, 200, preserve_newlines=False) or None,
        country_code=normalize_country_code(country_code),
        workplace_type=normalize_workplace_type(workplace_type),
        employment_type=normalize_text(
            employment_type, 64, preserve_newlines=False
        )
        or None,
        department=normalize_text(
            department, 200, preserve_newlines=False
        )
        or None,
        salary_text=normalize_text(
            salary_text, 200, preserve_newlines=False
        )
        or None,
        posted_at=normalize_datetime(posted_at),
        expires_at=normalize_datetime(expires_at),
        description_truncated=truncated,
        provider_metadata=_bounded_metadata(provider_metadata),
    )


def compute_content_hash(posting: NormalizedJobPosting) -> str:
    payload = {
        "title": normalize_text(
            posting.title, 300, preserve_newlines=False
        ).lower(),
        "description": posting.description,
        "location_text": (posting.location_text or "").lower(),
        "city": (posting.city or "").lower(),
        "region": (posting.region or "").lower(),
        "country_code": posting.country_code or "",
        "apply_url": posting.apply_url or "",
        "source_url": posting.source_url,
    }
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return sha256(encoded.encode("utf-8")).hexdigest()


def compute_dedupe_fingerprint(
    company_name: str, posting: NormalizedJobPosting
) -> str:
    description_prefix = normalize_text(
        posting.description[:500], 500, preserve_newlines=False
    ).lower()
    payload = "|".join(
        [
            normalize_text(
                company_name, 200, preserve_newlines=False
            ).lower(),
            normalize_text(
                posting.title, 300, preserve_newlines=False
            ).lower(),
            (posting.location_text or "").lower(),
            posting.country_code or "",
            description_prefix,
        ]
    )
    return sha256(payload.encode("utf-8")).hexdigest()
