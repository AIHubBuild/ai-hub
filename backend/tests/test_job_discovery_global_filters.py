"""Global Job Discovery filter tests."""

from datetime import datetime, timedelta, timezone

from app.models.job_discovery import JobPosting

from tests.job_discovery_helpers import (
    USER_A,
    add_posting,
    app,
    auth_headers,
    client,
    seed_company,
    seed_source,
)


def _seed_global_jobs(app):
    company = seed_company(app, name="Global Employer", website="https://global.example.com")
    source = seed_source(app, company, identifier="global-board")
    now = datetime.now(timezone.utc)
    specs = [
        {
            "id": "frontend",
            "title": "Senior Frontend Engineer",
            "description": (
                "English is required. Remote role. React and TypeScript. "
                "Visa sponsorship available. Relocation support. "
                "Bachelor's degree. 5+ years experience required."
            ),
            "country_code": "DE",
            "city": "Berlin",
            "region": "Berlin",
            "workplace_type": "remote",
            "employment_type": "Full-time",
            "salary_text": "EUR 70,000",
            "posted_at": now - timedelta(days=1),
        },
        {
            "id": "data",
            "title": "Junior Data Analyst",
            "description": "German is preferred. Hybrid role. SQL and Power BI.",
            "country_code": "FR",
            "city": "Paris",
            "region": "Ile-de-France",
            "workplace_type": "hybrid",
            "employment_type": "Contract",
            "salary_text": None,
            "posted_at": now - timedelta(days=20),
        },
        {
            "id": "support",
            "title": "IT Support Specialist",
            "description": "German and English are required. Onsite support role.",
            "country_code": "DE",
            "city": "Munich",
            "region": "Bavaria",
            "workplace_type": "onsite",
            "employment_type": "Full-time",
            "salary_text": None,
            "posted_at": now - timedelta(days=2),
        },
        {
            "id": "nurse",
            "title": "Registered Nurse",
            "description": "French is required. Onsite clinical role.",
            "country_code": "FR",
            "city": "Lyon",
            "region": "Auvergne-Rhone-Alpes",
            "workplace_type": "onsite",
            "employment_type": "Part-time",
            "salary_text": None,
            "posted_at": now - timedelta(days=3),
        },
        {
            "id": "ops",
            "title": "Operations Coordinator",
            "description": "Coordinate schedules and office operations.",
            "country_code": "NL",
            "city": "Amsterdam",
            "region": "North Holland",
            "workplace_type": "hybrid",
            "employment_type": "Full-time",
            "salary_text": None,
            "posted_at": now - timedelta(days=4),
        },
    ]
    for spec in specs:
        posting = add_posting(
            app,
            company,
            source,
            external_posting_id=spec["id"],
            title=spec["title"],
            description=spec["description"],
            country_code=spec["country_code"],
            city=spec["city"],
        )
        with app.state.session_factory() as session:
            row = session.get(JobPosting, posting.id)
            row.region = spec["region"]
            row.workplace_type = spec["workplace_type"]
            row.employment_type = spec["employment_type"]
            row.salary_text = spec["salary_text"]
            row.posted_at = spec["posted_at"]
            session.commit()
    return company, source, now


def _titles(response):
    return {item["title"] for item in response.json()["data"]["items"]}


def _get(client, params):
    return client.get(
        "/api/v1/job-discovery/jobs",
        headers=auth_headers(USER_A),
        params=params,
    )


def test_global_multi_country_and_remote_filters(app, client):
    _seed_global_jobs(app)

    all_countries = _get(
        client,
        [("country_codes", "DE"), ("country_codes", "FR")],
    )
    assert all_countries.status_code == 200
    assert all_countries.json()["data"]["total"] == 4

    remote = _get(
        client,
        [("country_codes", "DE"), ("workplace_type", "remote")],
    )
    assert _titles(remote) == {"Senior Frontend Engineer"}

    city = _get(client, {"city": "Lyon"})
    assert _titles(city) == {"Registered Nurse"}


def test_global_multi_language_and_requirement_status(app, client):
    _seed_global_jobs(app)

    english_or_german = _get(
        client,
        [("languages", "english"), ("languages", "german")],
    )
    assert english_or_german.json()["data"]["total"] == 3

    french = _get(client, [("languages", "french")])
    assert _titles(french) == {"Registered Nurse"}

    preferred_german = _get(
        client,
        [
            ("languages", "german"),
            ("language_status", "preferred"),
        ],
    )
    assert _titles(preferred_german) == {"Junior Data Analyst"}

    mandatory_german = _get(
        client,
        [
            ("languages", "german"),
            ("language_status", "mandatory"),
        ],
    )
    assert _titles(mandatory_german) == {"IT Support Specialist"}

    unspecified = _get(
        client,
        [("language_status", "unspecified"), ("country_codes", "NL")],
    )
    assert _titles(unspecified) == {"Operations Coordinator"}


def test_global_category_experience_date_and_combined_filters(app, client):
    _seed_global_jobs(app)

    category = _get(client, {"category": "data_analytics"})
    assert _titles(category) == {"Junior Data Analyst"}

    experience = _get(client, {"experience_level": "junior"})
    assert _titles(experience) == {"Junior Data Analyst"}

    recent = _get(
        client,
        {"posted_after": (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()},
    )
    assert recent.json()["data"]["total"] == 4

    combined = _get(
        client,
        [
            ("country_codes", "FR"),
            ("languages", "french"),
            ("workplace_type", "onsite"),
            ("category", "healthcare"),
        ],
    )
    assert _titles(combined) == {"Registered Nurse"}


def test_global_salary_visa_relocation_and_pagination(app, client):
    _seed_global_jobs(app)

    assert _titles(_get(client, {"has_salary": "true"})) == {
        "Senior Frontend Engineer"
    }
    assert _titles(_get(client, {"visa_sponsorship": "true"})) == {
        "Senior Frontend Engineer"
    }
    assert _titles(_get(client, {"relocation_assistance": "true"})) == {
        "Senior Frontend Engineer"
    }
    assert _titles(_get(client, {"education_requirement": "bachelor"})) == {
        "Senior Frontend Engineer"
    }
    assert _titles(_get(client, {"experience_requirement": "5+ years"})) == {
        "Senior Frontend Engineer"
    }

    first = _get(client, {"page": 1, "page_size": 2, "sort": "posted"})
    second = _get(client, {"page": 2, "page_size": 2, "sort": "posted"})
    third = _get(client, {"page": 3, "page_size": 2, "sort": "posted"})
    assert first.json()["data"]["total"] == 5
    assert first.json()["data"]["total_pages"] == 3
    assert len(first.json()["data"]["items"]) == 2
    assert len(second.json()["data"]["items"]) == 2
    assert len(third.json()["data"]["items"]) == 1


def test_us_uk_and_nigeria_country_filters(app, client):
    company = seed_company(
        app, name="Worldwide Employer", website="https://worldwide.example.com"
    )
    source = seed_source(app, company, identifier="worldwide-board")
    specs = [
        ("us-1", "US Engineer", "English required.", "US", "New York"),
        ("gb-1", "UK Support Analyst", "English required.", "GB", "London"),
        ("ng-1", "Nigeria Operations Analyst", "English required.", "NG", "Lagos"),
    ]
    for external_id, title, description, country, city in specs:
        add_posting(
            app,
            company,
            source,
            external_posting_id=external_id,
            title=title,
            description=description,
            country_code=country,
            city=city,
        )

    assert _titles(_get(client, {"country_codes": "US"})) == {"US Engineer"}
    assert _titles(_get(client, {"country_codes": "GB"})) == {
        "UK Support Analyst"
    }
    assert _titles(_get(client, {"country_codes": "NG"})) == {
        "Nigeria Operations Analyst"
    }
    assert _titles(
        _get(client, [("country_codes", "US"), ("country_codes", "GB")])
    ) == {"US Engineer", "UK Support Analyst"}
    assert _titles(
        _get(
            client,
            [
                ("country_codes", "NG"),
                ("languages", "english"),
                ("language_status", "mandatory"),
            ],
        )
    ) == {"Nigeria Operations Analyst"}
    assert _get(client, {"country_codes": "DE"}).json()["data"]["total"] == 0


def test_language_status_filter_works_without_selected_languages(app, client):
    _seed_global_jobs(app)

    unspecified = _get(client, {"language_status": "unspecified"})
    assert _titles(unspecified) == {"Operations Coordinator"}

    mandatory = _get(client, {"language_status": "mandatory"})
    assert _titles(mandatory) == {
        "Senior Frontend Engineer",
        "IT Support Specialist",
        "Registered Nurse",
    }

    preferred = _get(client, {"language_status": "preferred"})
    assert _titles(preferred) == {"Junior Data Analyst"}


def test_workplace_multi_category_unknown_and_combined_examples(app, client):
    company = seed_company(
        app, name="All Industry Employer", website="https://all.example.com"
    )
    source = seed_source(app, company, identifier="all-industry-board")
    specs = [
        (
            "remote-de-english",
            "Software Engineer",
            "English is required. Remote role. React.",
            "DE",
            "Berlin",
            "remote",
            "software_development",
        ),
        (
            "hybrid-fr-french",
            "Data Analyst",
            "French is preferred. Hybrid role. SQL.",
            "FR",
            "Paris",
            "hybrid",
            "data_analytics",
        ),
        (
            "onsite-es-spanish",
            "Registered Nurse",
            "Spanish is required. Onsite clinical role.",
            "ES",
            "Madrid",
            "onsite",
            "healthcare",
        ),
        (
            "remote-worldwide-english",
            "Customer Support Agent",
            "English is required. Fully remote worldwide.",
            None,
            None,
            "remote",
            "customer_service",
        ),
        (
            "hybrid-nl-english-german",
            "Sales Manager",
            "English is required. German is preferred. Hybrid.",
            "NL",
            "Amsterdam",
            "hybrid",
            "sales",
        ),
        (
            "onsite-ca-any",
            "Operations Coordinator",
            "Coordinate schedules.",
            "CA",
            "Toronto",
            "onsite",
            "operations",
        ),
        (
            "unknown-ie",
            "Generalist",
            "Various tasks.",
            "IE",
            "Dublin",
            "unknown",
            "other",
        ),
    ]
    for external_id, title, description, country, city, workplace, _category in specs:
        posting = add_posting(
            app,
            company,
            source,
            external_posting_id=external_id,
            title=title,
            description=description,
            country_code=country,
            city=city,
        )
        with app.state.session_factory() as session:
            row = session.get(JobPosting, posting.id)
            row.workplace_type = workplace
            session.commit()

    def titles(**params):
        return _titles(_get(client, params))

    assert titles(workplace_types=["remote", "hybrid"]) == {
        "Software Engineer",
        "Data Analyst",
        "Sales Manager",
        "Customer Support Agent",
    }
    assert titles(workplace_types=["onsite"]) == {
        "Registered Nurse",
        "Operations Coordinator",
    }
    assert titles(workplace_types=["unknown"]) == {"Generalist"}
    assert titles(categories=["software_development", "healthcare"]) == {
        "Software Engineer",
        "Registered Nurse",
    }
    assert titles(remote_scope="worldwide") == {"Customer Support Agent"}
    assert titles(remote_scope="location_restricted") == {"Software Engineer"}

    assert titles(
        country_codes=["DE"],
        languages=["english"],
        workplace_types=["remote"],
    ) == {"Software Engineer"}
    assert titles(
        country_codes=["FR"],
        languages=["french"],
        workplace_types=["hybrid"],
    ) == {"Data Analyst"}
    assert titles(
        country_codes=["ES"],
        languages=["spanish"],
        workplace_types=["onsite"],
    ) == {"Registered Nurse"}
    assert titles(
        languages=["english"],
        workplace_types=["remote"],
        remote_scope="worldwide",
    ) == {"Customer Support Agent"}
    assert titles(
        country_codes=["NL"],
        languages=["english", "german"],
        workplace_types=["hybrid"],
    ) == {"Sales Manager"}
    assert titles(
        country_codes=["CA"],
        workplace_types=["onsite"],
    ) == {"Operations Coordinator"}


def test_recent_date_filter_excludes_missing_dates_and_orders_by_posted(app, client):
    company = seed_company(
        app, name="Freshness Employer", website="https://fresh.example.com"
    )
    source = seed_source(app, company, identifier="freshness-board")
    now = datetime.now(timezone.utc)
    specs = [
        ("recent", "Recent Job", now - timedelta(hours=2)),
        ("older", "Older Job", now - timedelta(days=3)),
        ("missing", "Missing Date Job", None),
    ]
    for external_id, title, posted_at in specs:
        posting = add_posting(
            app,
            company,
            source,
            external_posting_id=external_id,
            title=title,
            description="English is required.",
            country_code="US",
        )
        if posted_at is not None:
            with app.state.session_factory() as session:
                row = session.get(JobPosting, posting.id)
                row.posted_at = posted_at
                session.commit()

    recent = _get(
        client,
        {
            "posted_after": (now - timedelta(days=7)).isoformat(),
            "sort": "posted",
        },
    )
    assert [item["title"] for item in recent.json()["data"]["items"]] == [
        "Recent Job",
        "Older Job",
    ]
    assert all(item["posted_at"] is not None for item in recent.json()["data"]["items"])

    all_jobs = _get(client, {"sort": "posted"})
    titles = [item["title"] for item in all_jobs.json()["data"]["items"]]
    assert titles == ["Recent Job", "Older Job", "Missing Date Job"]
    assert all_jobs.json()["data"]["items"][-1]["posted_at"] is None


def test_date_boundaries_and_inactive_status_filtering(app, client):
    company = seed_company(
        app, name="Boundary Employer", website="https://boundary.example.com"
    )
    source = seed_source(app, company, identifier="boundary-board")
    now = datetime.now(timezone.utc)
    specs = [
        ("inside-24h", "Inside 24 Hours", now - timedelta(hours=23), "active"),
        ("outside-24h", "Outside 24 Hours", now - timedelta(hours=25), "active"),
        ("stale", "Stale Job", now - timedelta(hours=1), "stale"),
        ("closed", "Closed Job", now - timedelta(hours=1), "closed"),
    ]
    for external_id, title, posted_at, status in specs:
        posting = add_posting(
            app,
            company,
            source,
            external_posting_id=external_id,
            title=title,
            description="English is required.",
            country_code="GB",
            status=status,
        )
        with app.state.session_factory() as session:
            row = session.get(JobPosting, posting.id)
            row.posted_at = posted_at
            session.commit()

    last_24h = _get(
        client,
        {
            "posted_after": (now - timedelta(hours=24)).isoformat(),
            "sort": "posted",
        },
    )
    assert [item["title"] for item in last_24h.json()["data"]["items"]] == [
        "Inside 24 Hours"
    ]
