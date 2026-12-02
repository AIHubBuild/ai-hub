"""Language-aware Job Discovery tests."""

from app.domains.job_discovery.language import (
    classify_language_requirements,
    matches_language_filter,
    matches_languages_filter,
)
from tests.job_discovery_helpers import (
    USER_A,
    add_posting,
    app,
    auth_headers,
    client,
    seed_company,
    seed_source,
)

ENGLISH_ONLY = "English is required. German is not required."
GERMAN_ONLY = "Fluent German is required."
ENGLISH_WITH_GERMAN_PREFERRED = (
    "English is required. German is a plus."
)
UNSPECIFIED = "We build reliable software for our customers."
MENTION_ONLY = "We serve German customers from our Berlin office."


def test_english_only_role_is_classified_correctly():
    info = classify_language_requirements(ENGLISH_ONLY)

    assert info["working_language"] == "English"
    assert info["mandatory"] == ["English"]
    assert info["preferred"] == []
    assert info["optional"] == ["German"]
    assert info["requirements_specified"] is True
    assert matches_language_filter(info, "english") is True
    assert matches_language_filter(info, "german") is False


def test_german_only_role_is_classified_correctly():
    info = classify_language_requirements(GERMAN_ONLY)

    assert info["working_language"] == "German"
    assert info["mandatory"] == ["German"]
    assert len(info["preferred"]) == 0
    assert matches_language_filter(info, "english") is False
    assert matches_language_filter(info, "german") is True


def test_english_role_with_german_preferred_is_not_excluded_from_english():
    info = classify_language_requirements(ENGLISH_WITH_GERMAN_PREFERRED)

    assert info["mandatory"] == ["English"]
    assert info["preferred"] == ["German"]
    assert matches_language_filter(info, "english") is True
    # German is only preferred; English being mandatory blocks a
    # German-only search, but it must not block the English search.
    assert matches_language_filter(info, "german") is False


def test_mandatory_and_preferred_are_distinguished():
    info = classify_language_requirements(
        "German is mandatory. English is preferred."
    )

    assert info["mandatory"] == ["German"]
    assert info["preferred"] == ["English"]
    assert info["optional"] == []
    assert info["working_language"] == "German"


def test_optional_language_is_distinguished():
    info = classify_language_requirements("German is optional.")

    assert info["mandatory"] == []
    assert info["preferred"] == []
    assert info["optional"] == ["German"]
    assert info["requirements_specified"] is True


def test_unspecified_language_requirements_are_not_invented():
    info = classify_language_requirements(UNSPECIFIED)

    assert info == {
        "working_language": "Not specified",
        "mandatory": [],
        "preferred": [],
        "optional": [],
        "requirements_specified": False,
    }
    assert matches_language_filter(info, "english") is True
    assert matches_language_filter(info, "german") is True


def test_a_bare_language_mention_is_not_mandatory():
    info = classify_language_requirements(MENTION_ONLY)

    assert info["mandatory"] == []
    assert info["preferred"] == []
    assert info["optional"] == []
    assert info["working_language"] == "Not specified"
    assert info["requirements_specified"] is False


def test_sufficient_english_is_working_language_not_mandatory():
    info = classify_language_requirements(
        "English is sufficient and German is not required."
    )

    assert info["mandatory"] == []
    assert info["working_language"] == "English"
    assert info["optional"] == ["German"]


def test_german_language_phrases_are_recognised():
    mandatory = classify_language_requirements("Deutschkenntnisse erforderlich")
    preferred = classify_language_requirements("Englisch von Vorteil")

    assert mandatory["mandatory"] == ["German"]
    assert preferred["preferred"] == ["English"]


def seed_language_postings(app):
    company = seed_company(
        app, name="Language Company", website="https://language.example.com"
    )
    source = seed_source(app, company, identifier="language-board")
    postings = [
        ("english-only", "English Support", ENGLISH_ONLY),
        ("german-only", "German Support", GERMAN_ONLY),
        (
            "english-german-preferred",
            "English With German Preferred",
            ENGLISH_WITH_GERMAN_PREFERRED,
        ),
        ("unspecified", "Unspecified Role", UNSPECIFIED),
        ("mention-only", "German Customers Mention", MENTION_ONLY),
    ]
    created = []
    for external_id, title, description in postings:
        created.append(
            add_posting(
                app,
                company,
                source,
                external_posting_id=external_id,
                title=title,
                description=description,
            )
        )
    return created


def titles(response):
    return {item["title"] for item in response.json()["data"]["items"]}


def test_job_list_language_filter_english(app, client):
    seed_language_postings(app)

    response = client.get(
        "/api/v1/job-discovery/jobs",
        params={"language": "english"},
        headers=auth_headers(USER_A),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 4
    assert titles(response) == {
        "English Support",
        "English With German Preferred",
        "Unspecified Role",
        "German Customers Mention",
    }


def test_job_list_language_filter_german(app, client):
    seed_language_postings(app)

    response = client.get(
        "/api/v1/job-discovery/jobs",
        params={"language": "german"},
        headers=auth_headers(USER_A),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 3
    assert titles(response) == {
        "German Support",
        "Unspecified Role",
        "German Customers Mention",
    }


def test_job_list_language_filter_english_or_german(app, client):
    seed_language_postings(app)

    response = client.get(
        "/api/v1/job-discovery/jobs",
        params={"language": "english_or_german"},
        headers=auth_headers(USER_A),
    )

    assert response.status_code == 200
    assert response.json()["data"]["total"] == 5


def test_job_detail_includes_language_classification(app, client):
    postings = seed_language_postings(app)
    english_only = next(
        posting for posting in postings if posting.title == "English Support"
    )

    response = client.get(
        f"/api/v1/job-discovery/jobs/{english_only.id}",
        headers=auth_headers(USER_A),
    )

    assert response.status_code == 200
    language = response.json()["data"]["language"]
    assert language["working_language"] == "English"
    assert language["mandatory"] == ["English"]
    assert language["preferred"] == []
    assert language["optional"] == ["German"]


def test_job_list_rejects_unknown_language_filter(app, client):
    seed_language_postings(app)

    response = client.get(
        "/api/v1/job-discovery/jobs",
        params={"language": "french"},
        headers=auth_headers(USER_A),
    )

    assert response.status_code == 422


def test_additional_global_languages_are_classified():
    french = classify_language_requirements("French is required.")
    spanish = classify_language_requirements("Spanish is a plus.")
    dutch = classify_language_requirements("Dutch is preferred.")
    japanese = classify_language_requirements("Japanese fluency required.")

    assert french["mandatory"] == ["French"]
    assert spanish["preferred"] == ["Spanish"]
    assert dutch["preferred"] == ["Dutch"]
    assert japanese["mandatory"] == ["Japanese"]


def test_multi_language_filter_matches_selected_languages():
    info = classify_language_requirements(
        "English and German are required. French is a plus."
    )

    assert matches_languages_filter(info, ["english", "german"]) is True
    assert matches_languages_filter(
        info, ["english", "german", "french"]
    ) is True
    assert matches_languages_filter(info, ["french"]) is False
    assert matches_languages_filter(info, ["spanish"]) is False
    assert matches_languages_filter(info, ["french"], status="preferred") is True
    assert matches_languages_filter(info, ["english"], status="mandatory") is True
    assert matches_languages_filter(info, ["french"], status="mandatory") is False


def test_preferred_language_is_not_mandatory_and_unspecified_is_explicit():
    preferred = classify_language_requirements("German is preferred.")
    unspecified = classify_language_requirements("We build software.")

    assert preferred["mandatory"] == []
    assert preferred["preferred"] == ["German"]
    assert matches_languages_filter(preferred, ["german"]) is True
    assert matches_languages_filter(preferred, ["german"], status="mandatory") is False
    assert matches_languages_filter(unspecified, ["french"], status="unspecified") is True
    assert matches_languages_filter(unspecified, ["french"]) is False
