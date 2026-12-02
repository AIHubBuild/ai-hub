"""Language requirement classification for job descriptions.

The classifier is deliberately conservative: a language is only treated as
mandatory or preferred when the description contains an explicit modality
cue near the language name. A bare mention (for example "German customers")
is not a requirement.
"""

from __future__ import annotations

import re
from typing import Any

ENGLISH = "English"
GERMAN = "German"
FRENCH = "French"
SPANISH = "Spanish"
PORTUGUESE = "Portuguese"
ITALIAN = "Italian"
DUTCH = "Dutch"
ARABIC = "Arabic"
CHINESE = "Chinese"
JAPANESE = "Japanese"
NOT_SPECIFIED = "Not specified"

LANGUAGES = (
    ENGLISH,
    GERMAN,
    FRENCH,
    SPANISH,
    PORTUGUESE,
    ITALIAN,
    DUTCH,
    ARABIC,
    CHINESE,
    JAPANESE,
)

LANGUAGE_FILTER_VALUES = {
    "english": ENGLISH,
    "german": GERMAN,
    "french": FRENCH,
    "spanish": SPANISH,
    "portuguese": PORTUGUESE,
    "italian": ITALIAN,
    "dutch": DUTCH,
    "arabic": ARABIC,
    "chinese": CHINESE,
    "japanese": JAPANESE,
}

MANDATORY = "mandatory"
PREFERRED = "preferred"
OPTIONAL = "optional"
WORKING = "working"

_LANGUAGE_ALIASES = {
    ENGLISH: r"(?:english|englisch\w*)",
    GERMAN: (
        r"(?:german|deutsch(?:e|en|er|es|kenntnisse|sprachig|"
        r"sprachige|sprachigen|sprachiger)?)"
    ),
    FRENCH: r"(?:french|fran[cç]ais|französisch\w*)",
    SPANISH: r"(?:spanish|espa[nñ]ol|spanisch\w*)",
    PORTUGUESE: r"(?:portuguese|portugu[eê]s|portugiesisch\w*)",
    ITALIAN: r"(?:italian|italiano|italienisch\w*)",
    DUTCH: r"(?:dutch|nederlands|holländisch\w*|niederländisch\w*)",
    ARABIC: r"(?:arabic|arabisch\w*|العربية)",
    CHINESE: r"(?:chinese|mandarin|chinesisch\w*|中文)",
    JAPANESE: r"(?:japanese|japanisch\w*|日本語)",
}

# Cues stay close to the language name and never cross a clause boundary.
_GAP = r"[^.;,!?\n]{0,40}"
_MAX_CUE_DISTANCE = 40

_CLAUSE_SPLIT_RE = re.compile(r"[.;,!?\n]+")

_PREFERRED_CUES = (
    r"preferred|preferably|advantage|advantageous|a plus|nice to have|"
    r"beneficial|desirable|bonus|ideally|von vorteil|wünschenswert|"
    r"wunschenswert|bevorzugt|idealerweise|gerne"
)
_MANDATORY_CUES = (
    r"required|requirement|must|essential|mandatory|fluent|fluency|"
    r"proficient|proficiency|native|business fluent|working proficiency|"
    r"c1|c2|b2|verhandlungssicher|fließend|fliessend|zwingend|"
    r"erforderlich|vorausgesetzt|notwendig|muttersprache"
)
_OPTIONAL_CUES = (
    r"not\s+(?:required|mandatory|necessary|needed)|optional|"
    r"nicht\s+(?:erforderlich|zwingend|notwendig|vorausgesetzt)"
)
_WORKING_CUES = (
    r"working language|company language|office language|team language|"
    r"business language|corporate language|primary language|main language|"
    r"arbeitssprache|unternehmenssprache|bürosprache|buerosprache|"
    r"sufficient|enough"
)

_CUE_PATTERNS = {
    "not_preferred": re.compile(
        r"not\s+preferred|nicht\s+bevorzugt", re.IGNORECASE
    ),
    PREFERRED: re.compile(_PREFERRED_CUES, re.IGNORECASE),
    OPTIONAL: re.compile(_OPTIONAL_CUES, re.IGNORECASE),
    MANDATORY: re.compile(_MANDATORY_CUES, re.IGNORECASE),
    WORKING: re.compile(_WORKING_CUES, re.IGNORECASE),
}

_ALIAS_PATTERNS = {
    language: re.compile(alias, re.IGNORECASE)
    for language, alias in _LANGUAGE_ALIASES.items()
}

_WORKING_PATTERNS = {
    language: re.compile(
        rf"(?:(?:working|company|office|team|business|corporate|"
        rf"primary|main)\s+language{_GAP}{alias}|"
        rf"{alias}{_GAP}(?:working|company|office|team|business|"
        rf"corporate|primary|main)\s+language|"
        rf"{alias}[-\s]speaking\s+(?:team|office|environment|company|"
        rf"organisation|organization|workplace|culture|workforce)|"
        rf"(?:work|working|communicate|communicating)\s+in\s+{alias}|"
        rf"{alias}\s+(?:is|as)\s+(?:the\s+)?(?:working|company|"
        rf"office|team|business)\s+language|"
        rf"{alias}\s+(?:is|as)\s+(?:sufficient|enough)|"
        rf"{alias}{_GAP}(?:is\s+)?(?:sufficient|enough)|"
        rf"(?:arbeitssprache|unternehmenssprache|bürosprache|"
        rf"buerosprache){_GAP}{alias}|"
        rf"{alias}{_GAP}(?:arbeitssprache|unternehmenssprache|"
        rf"bürosprache|buerosprache))",
        re.IGNORECASE,
    )
    for language, alias in _LANGUAGE_ALIASES.items()
}

_NO_LANGUAGE_PATTERNS = {
    language: re.compile(
        rf"\b(?:no|kein(?:e|en)?)\s+(?:[a-zäöüß]+\s+){{0,2}}{alias}\b",
        re.IGNORECASE,
    )
    for language, alias in _LANGUAGE_ALIASES.items()
}


def _distance(
    language_start: int,
    language_end: int,
    cue_start: int,
    cue_end: int,
) -> int:
    if cue_start >= language_end:
        return cue_start - language_end
    if language_start >= cue_end:
        return language_start - cue_end
    return 0


def _cue_candidates(clause: str) -> list[tuple[str, int, int]]:
    candidates: list[tuple[str, int, int]] = []
    for kind, pattern in _CUE_PATTERNS.items():
        for match in pattern.finditer(clause):
            candidates.append((kind, match.start(), match.end()))
    return candidates


def _status_for_clause(
    clause: str, language: str, alias_pattern: re.Pattern[str]
) -> str | None:
    language_matches = list(alias_pattern.finditer(clause))
    if not language_matches:
        return None

    candidates = _cue_candidates(clause)
    no_language = _NO_LANGUAGE_PATTERNS[language].search(clause)

    statuses: list[str] = []
    for language_match in language_matches:
        if no_language is not None:
            distance = _distance(
                language_match.start(),
                language_match.end(),
                no_language.start(),
                no_language.end(),
            )
            if distance <= _MAX_CUE_DISTANCE:
                statuses.append(OPTIONAL)
                continue

        local: list[tuple[int, str]] = []
        for kind, cue_start, cue_end in candidates:
            distance = _distance(
                language_match.start(),
                language_match.end(),
                cue_start,
                cue_end,
            )
            if distance <= _MAX_CUE_DISTANCE:
                local.append((distance, kind))

        if not local:
            continue
        if any(kind == "not_preferred" for _, kind in local):
            statuses.append(OPTIONAL)
        elif any(kind == PREFERRED for _, kind in local):
            statuses.append(PREFERRED)
        else:
            distance, kind = min(
                local,
                key=lambda item: (
                    item[0],
                    0 if item[1] == OPTIONAL else 1 if item[1] == MANDATORY else 2,
                ),
            )
            statuses.append(kind)

    for status in (MANDATORY, PREFERRED, OPTIONAL):
        if status in statuses:
            return status
    return None


def _status_for(text: str, language: str) -> str | None:
    alias_pattern = _ALIAS_PATTERNS[language]
    statuses = [
        status
        for clause in _CLAUSE_SPLIT_RE.split(text)
        if (status := _status_for_clause(clause, language, alias_pattern))
    ]
    for status in (MANDATORY, PREFERRED, OPTIONAL):
        if status in statuses:
            return status
    return None


def _working_languages(text: str) -> list[str]:
    return [
        language
        for language in LANGUAGES
        if _WORKING_PATTERNS[language].search(text)
    ]


def _format_working(languages: list[str]) -> str:
    if not languages:
        return NOT_SPECIFIED
    if len(languages) == 1:
        return languages[0]
    return " and ".join(languages)


def classify_language_requirements(description: str | None) -> dict[str, Any]:
    """Classify language requirements from a plain-text job description."""
    text = (description or "").lower()

    statuses = {
        language: _status_for(text, language)
        for language in LANGUAGES
    }
    mandatory = [
        language
        for language in LANGUAGES
        if statuses[language] == MANDATORY
    ]
    preferred = [
        language
        for language in LANGUAGES
        if statuses[language] == PREFERRED
    ]
    optional = [
        language
        for language in LANGUAGES
        if statuses[language] == OPTIONAL
    ]

    working = _working_languages(text)
    if not working and mandatory:
        working = mandatory

    return {
        "working_language": _format_working(working),
        "mandatory": mandatory,
        "preferred": preferred,
        "optional": optional,
        "requirements_specified": bool(mandatory or preferred or optional),
    }


def matches_language_filter(
    language_info: dict[str, Any], filter_value: str | None
) -> bool:
    """Return whether a classified job matches an English/German filter.

    Unspecified requirements are kept in every filter rather than guessing.
    A single-language filter excludes roles that mandatorily require the
    other language, but a role with the other language merely preferred is
    still included.
    """
    if not filter_value:
        return True

    mandatory = set(language_info.get("mandatory") or [])
    detected = (
        mandatory
        | set(language_info.get("preferred") or [])
        | set(language_info.get("optional") or [])
    )
    working = language_info.get("working_language") or NOT_SPECIFIED
    english_signal = ENGLISH in detected or ENGLISH in working
    german_signal = GERMAN in detected or GERMAN in working
    unspecified = (
        not language_info.get("requirements_specified")
        and working == NOT_SPECIFIED
    )

    if filter_value == "english":
        return (
            (english_signal or unspecified) and GERMAN not in mandatory
        )
    if filter_value == "german":
        return (
            (german_signal or unspecified) and ENGLISH not in mandatory
        )
    if filter_value == "english_or_german":
        return english_signal or german_signal or unspecified
    return True


def canonical_languages(values: list[str] | None) -> list[str]:
    selected: list[str] = []
    for value in values or []:
        item = (value or "").strip().lower()
        if not item:
            continue
        canonical = LANGUAGE_FILTER_VALUES.get(item)
        if canonical is None:
            continue
        if canonical not in selected:
            selected.append(canonical)
    return selected


def matches_languages_filter(
    language_info: dict[str, Any],
    filter_values: list[str] | None,
    *,
    status: str = "any",
) -> bool:
    """Match one or more selected languages and an optional requirement status."""
    selected = set(canonical_languages(filter_values))
    if not selected and status == "any":
        return True

    mandatory = set(language_info.get("mandatory") or [])
    preferred = set(language_info.get("preferred") or [])
    optional = set(language_info.get("optional") or [])
    working_text = language_info.get("working_language") or NOT_SPECIFIED
    working = set(
        canonical_languages(
            [part.strip() for part in working_text.split(" and ")]
        )
    )
    unspecified = (
        not language_info.get("requirements_specified")
        and working_text == NOT_SPECIFIED
    )

    if status == "mandatory":
        return bool(mandatory & selected) if selected else bool(mandatory)
    if status == "preferred":
        return bool(preferred & selected) if selected else bool(preferred)
    if status == "optional":
        return bool(optional & selected) if selected else bool(optional)
    if status == "unspecified":
        return unspecified
    if not selected:
        return True

    # "any" means any selected language is represented. Roles that
    # mandatorily require a language outside the selection are excluded;
    # preferred-only unselected languages do not exclude the role.
    if mandatory - selected:
        return False
    return bool((mandatory | preferred | optional | working) & selected)
