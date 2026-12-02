"""Read-time category and skill extraction tests."""

from app.domains.job_discovery.classification import (
    category_label,
    classify_job_category,
    extract_skills,
)


def test_requested_job_categories_are_classified_from_titles():
    cases = {
        "IT Support Engineer": "it_support",
        "Helpdesk Technician": "it_support",
        "Desktop Support Engineer": "desktop_support",
        "EUC Engineer": "desktop_support",
        "IT Administrator": "it_administration",
        "System Administrator": "it_administration",
        "Microsoft 365 / Intune Support": "microsoft_365_intune",
        "Junior Data Analyst": "data_analyst",
        "Junior Data Engineer": "data_engineer",
    }
    for title, expected in cases.items():
        assert classify_job_category(title, "") == expected


def test_category_uses_description_only_with_clear_signals():
    assert (
        classify_job_category(
            "Engineer",
            "You will administer Microsoft 365 and Intune for users.",
        )
        == "microsoft_365_intune"
    )
    assert classify_job_category("Generalist", "Work with people.") == "other"


def test_category_labels_are_human_readable():
    assert category_label("it_support") == "IT Support / Helpdesk"
    assert category_label("data_engineer") == "Data Engineer"
    assert category_label("unknown") == "Other"


def test_skills_are_extracted_only_when_present_and_bounded():
    skills = extract_skills(
        "IT Support Engineer",
        "Support Active Directory, Microsoft 365, Intune, PowerShell, "
        "VPN, DNS and ServiceNow.",
    )
    assert skills == [
        "Active Directory",
        "Microsoft 365",
        "Intune",
        "PowerShell",
        "DNS",
        "VPN",
        "ServiceNow",
    ]
    assert extract_skills("Generalist", "Work with people.") == []


def test_global_category_groups_cover_non_it_roles():
    from app.domains.job_discovery.classification import (
        classify_category_group,
    )

    assert (
        classify_category_group("Software Engineer", "")
        == "software_development"
    )
    assert (
        classify_category_group("IT Support Specialist", "")
        == "it_support_infrastructure"
    )
    assert classify_category_group("Data Analyst", "") == "data_analytics"
    assert classify_category_group("Financial Controller", "") == "finance"
    assert classify_category_group("Registered Nurse", "") == "healthcare"
    assert classify_category_group("Sales Manager", "") == "sales"
    assert (
        classify_category_group("Operations Coordinator", "")
        == "operations"
    )
    assert classify_category_group("Teacher", "") == "education"
    assert (
        classify_category_group("Cybersecurity Analyst", "")
        == "cybersecurity"
    )
    assert (
        classify_category_group("Machine Learning Engineer", "")
        == "artificial_intelligence"
    )
    assert (
        classify_category_group("Human Resources Manager", "")
        == "human_resources"
    )
    assert classify_category_group("Marketing Manager", "") == "marketing"
    assert classify_category_group("Hotel Manager", "") == "hospitality_tourism"
    assert classify_category_group("Legal Counsel", "") == "legal"
    assert classify_category_group("Research Scientist", "") == "research"


def test_experience_levels_are_classified_conservatively():
    from app.domains.job_discovery.classification import (
        classify_experience_level,
    )

    assert classify_experience_level("Senior Engineer", "") == "senior"
    assert classify_experience_level("Junior Data Analyst", "") == "junior"
    assert classify_experience_level("Working Student IT", "") == "internship"
    assert classify_experience_level("Engineering Manager", "") == "management"
    assert classify_experience_level("Generalist", "") == "unspecified"


def test_explicit_job_flags_are_detected_without_invention():
    from app.domains.job_discovery.classification import detect_job_flags

    flags = detect_job_flags(
        "Senior Engineer",
        (
            "Visa sponsorship available. Relocation support provided. "
            "Bachelor's degree and 5+ years experience required."
        ),
    )
    assert flags["visa_sponsorship"] is True
    assert flags["relocation_assistance"] is True
    assert flags["education_requirement"] == "Bachelor's degree"
    assert flags["experience_requirement"] == "5+ years experience"
    assert flags["experience_min_years"] == 5

    empty = detect_job_flags("Generalist", "Work with people.")
    assert empty["visa_sponsorship"] is None
    assert empty["relocation_assistance"] is None
    assert empty["education_requirement"] is None
    assert empty["experience_requirement"] is None
