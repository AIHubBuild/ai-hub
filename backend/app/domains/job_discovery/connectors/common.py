"""Shared parsing helpers for public ATS connectors."""

from __future__ import annotations

from datetime import datetime, timezone
import re

from app.domains.job_discovery.connectors.base import (
    CareerSourceRef,
    ConnectorError,
)
from app.domains.job_discovery.http_runtime import ProviderRuntimeError
from app.domains.job_discovery.http_safety import SafeHttpFetchError

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")

_COUNTRY_SIGNALS = {
    "united states": "US",
    "united states of america": "US",
    "usa": "US",
    "u.s.": "US",
    "u.s.a.": "US",
    "united kingdom": "GB",
    "great britain": "GB",
    "uk": "GB",
    "u.k.": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "northern ireland": "GB",
    "nigeria": "NG",
    "lagos": "NG",
    "abuja": "NG",
    "germany": "DE",
    "deutschland": "DE",
    "berlin": "DE",
    "munich": "DE",
    "münchen": "DE",
    "hamburg": "DE",
    "cologne": "DE",
    "köln": "DE",
    "frankfurt": "DE",
    "stuttgart": "DE",
    "düsseldorf": "DE",
    "dusseldorf": "DE",
    "leipzig": "DE",
    "dresden": "DE",
    "nuremberg": "DE",
    "nürnberg": "DE",
    "hannover": "DE",
    "bremen": "DE",
    "dortmund": "DE",
    "bonn": "DE",
    "karlsruhe": "DE",
    "mannheim": "DE",
    "augsburg": "DE",
    "wiesbaden": "DE",
    "münster": "DE",
    "freiburg": "DE",
    "aachen": "DE",
    "mainz": "DE",
    "potsdam": "DE",
    "france": "FR",
    "paris": "FR",
    "lyon": "FR",
    "netherlands": "NL",
    "amsterdam": "NL",
    "rotterdam": "NL",
    "canada": "CA",
    "toronto": "CA",
    "vancouver": "CA",
    "montreal": "CA",
    "australia": "AU",
    "sydney": "AU",
    "melbourne": "AU",
    "india": "IN",
    "bangalore": "IN",
    "bengaluru": "IN",
    "mumbai": "IN",
    "new delhi": "IN",
    "delhi": "IN",
    "spain": "ES",
    "madrid": "ES",
    "barcelona": "ES",
    "italy": "IT",
    "rome": "IT",
    "milan": "IT",
    "portugal": "PT",
    "lisbon": "PT",
    "porto": "PT",
    "poland": "PL",
    "warsaw": "PL",
    "krakow": "PL",
    "philippines": "PH",
    "manila": "PH",
    "new zealand": "NZ",
    "auckland": "NZ",
    "singapore": "SG",
    "ireland": "IE",
    "dublin": "IE",
    "belgium": "BE",
    "brussels": "BE",
    "austria": "AT",
    "vienna": "AT",
    "wien": "AT",
    "switzerland": "CH",
    "zurich": "CH",
    "zürich": "CH",
    "geneva": "CH",
    "sweden": "SE",
    "stockholm": "SE",
    "denmark": "DK",
    "copenhagen": "DK",
    "norway": "NO",
    "oslo": "NO",
    "finland": "FI",
    "helsinki": "FI",
    "czech republic": "CZ",
    "czechia": "CZ",
    "prague": "CZ",
    "praha": "CZ",
    "romania": "RO",
    "bucharest": "RO",
    "hungary": "HU",
    "budapest": "HU",
    "greece": "GR",
    "athens": "GR",
    "turkey": "TR",
    "istanbul": "TR",
    "united arab emirates": "AE",
    "uae": "AE",
    "dubai": "AE",
    "abu dhabi": "AE",
    "saudi arabia": "SA",
    "riyadh": "SA",
    "israel": "IL",
    "tel aviv": "IL",
    "south africa": "ZA",
    "cape town": "ZA",
    "johannesburg": "ZA",
    "brazil": "BR",
    "sao paulo": "BR",
    "são paulo": "BR",
    "rio de janeiro": "BR",
    "mexico": "MX",
    "mexico city": "MX",
    "argentina": "AR",
    "buenos aires": "AR",
    "chile": "CL",
    "santiago": "CL",
    "colombia": "CO",
    "bogota": "CO",
    "bogotá": "CO",
    "japan": "JP",
    "tokyo": "JP",
    "osaka": "JP",
    "china": "CN",
    "shanghai": "CN",
    "beijing": "CN",
    "shenzhen": "CN",
    "hong kong": "HK",
    "south korea": "KR",
    "seoul": "KR",
    "malaysia": "MY",
    "kuala lumpur": "MY",
    "indonesia": "ID",
    "jakarta": "ID",
    "thailand": "TH",
    "bangkok": "TH",
    "vietnam": "VN",
    "ho chi minh": "VN",
    "hanoi": "VN",
    "pakistan": "PK",
    "karachi": "PK",
    "lahore": "PK",
    "bangladesh": "BD",
    "dhaka": "BD",
    "egypt": "EG",
    "cairo": "EG",
    "kenya": "KE",
    "nairobi": "KE",
    "ghana": "GH",
    "accra": "GH",
}

_EMPLOYMENT_TERMS = (
    ("full-time", "Full-time"),
    ("full time", "Full-time"),
    ("part-time", "Part-time"),
    ("part time", "Part-time"),
    ("working student", "Working student"),
    ("werkstudent", "Working student"),
    ("internship", "Internship"),
    ("praktikum", "Internship"),
    ("apprenticeship", "Apprenticeship"),
    ("ausbildung", "Apprenticeship"),
    ("freelance", "Freelance"),
    ("contract", "Contract"),
    ("permanent", "Permanent"),
)


def require_board_identifier(source: CareerSourceRef) -> str:
    identifier = (source.identifier or "").strip()
    if not _IDENTIFIER_RE.fullmatch(identifier):
        raise ConnectorError(
            "invalid_board_identifier",
            "The board identifier is invalid or unverified.",
        )
    return identifier


def as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def first_text(*values: object) -> str:
    for value in values:
        text = as_text(value)
        if text:
            return text
    return ""


def parse_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str) and value.strip():
        try:
            result = datetime.fromisoformat(
                value.strip().replace("Z", "+00:00")
            )
        except ValueError:
            return None
    else:
        return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def parse_epoch(value: object) -> datetime | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    if seconds > 10_000_000_000:
        seconds /= 1000
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def normalize_workplace_type(value: object) -> str | None:
    lowered = as_text(value).lower()
    if not lowered:
        return None
    if "hybrid" in lowered:
        return "hybrid"
    if "remote" in lowered:
        return "remote"
    if "on-site" in lowered or "on site" in lowered or "onsite" in lowered:
        return "onsite"
    if "office" in lowered or "vor ort" in lowered:
        return "onsite"
    return None


def infer_workplace_type(explicit: object, *texts: object) -> str:
    normalized = normalize_workplace_type(explicit)
    if normalized is not None:
        return normalized
    joined = " ".join(as_text(value) for value in texts).lower()
    if re.search(
        r"\b(?:fully remote|remote[- ]first|remote work|remote position|"
        r"home ?office|work from home|telecommut\w*)\b",
        joined,
    ):
        return "remote"
    if re.search(r"\bhybrid\b", joined):
        return "hybrid"
    if re.search(r"\b(?:on-?site|in[- ]office|office[- ]based|vor ort)\b", joined):
        return "onsite"
    return "unknown"


def infer_employment_type(explicit: object, *texts: object) -> str | None:
    explicit_text = as_text(explicit)
    if explicit_text:
        return explicit_text[:64]
    joined = " ".join(as_text(value) for value in texts).lower()
    for needle, label in _EMPLOYMENT_TERMS:
        if re.search(rf"\b{re.escape(needle)}\b", joined):
            return label
    return None


def infer_country_code(*texts: object) -> str | None:
    joined = " ".join(as_text(value) for value in texts).lower()
    if not joined:
        return None
    for signal, code in _COUNTRY_SIGNALS.items():
        if re.search(rf"(?<![a-z]){re.escape(signal)}(?![a-z])", joined):
            return code
    return None


def infer_region(location_text: object) -> str | None:
    text = as_text(location_text)
    if not text:
        return None
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if len(parts) < 3:
        return None
    candidate = parts[1]
    if len(candidate) > 200:
        return None
    lowered = candidate.lower()
    if any(
        re.search(rf"(?<![a-z]){re.escape(signal)}(?![a-z])", lowered)
        for signal in _COUNTRY_SIGNALS
    ):
        return None
    return candidate


def infer_city(location_text: object) -> str | None:
    text = as_text(location_text)
    if not text or text.lower().startswith("remote"):
        return None
    first = text.split(",", 1)[0].strip()
    if not first or first.lower() in {"remote", "hybrid", "on-site", "onsite"}:
        return None
    return first[:200]


def connector_error_from(exc: Exception) -> ConnectorError:
    """Translate a safe-client/runtime failure into a stable connector error."""
    if isinstance(exc, SafeHttpFetchError):
        status = exc.status
        code = exc.code or "provider_request_failed"
        lowered = code.lower()
        if status == 404:
            code = "invalid_board_identifier"
        elif status == 429:
            code = "provider_rate_limited"
        elif "timeout" in lowered:
            code = "provider_timeout"
        elif status is not None and status >= 500:
            code = "provider_unavailable"
        else:
            code = "provider_request_failed"
        return ConnectorError(
            code,
            "The job provider request failed.",
            http_status=status,
        )
    if isinstance(exc, ProviderRuntimeError):
        return ConnectorError(
            exc.code or "provider_runtime_error",
            "The job provider request failed.",
        )
    return ConnectorError(
        "provider_request_failed",
        "The job provider request failed.",
    )
