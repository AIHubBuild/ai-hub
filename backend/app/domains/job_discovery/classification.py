"""Conservative read-time job category and skill extraction.

Nothing is persisted or invented: a category is only assigned from explicit
title/description text, and skills are only returned when the phrase appears.
"""

from __future__ import annotations

import re

CATEGORY_LABELS = {
    "it_support": "IT Support / Helpdesk",
    "desktop_support": "Desktop Support / EUC Engineer",
    "it_administration": "IT Administrator",
    "microsoft_365_intune": "Microsoft 365 / Intune Support",
    "data_analyst": "Data Analyst",
    "data_engineer": "Data Engineer",
    "other": "Other",
}

_CATEGORY_SIGNALS = (
    (
        "microsoft_365_intune",
        (
            "microsoft 365",
            "m365",
            "office 365",
            "intune",
            "endpoint manager",
            "azure ad",
            "entra id",
        ),
    ),
    (
        "data_engineer",
        (
            "data engineer",
            "data pipeline",
            "data platform",
            "etl",
            "airflow",
            "dbt",
            "spark",
            "kafka",
        ),
    ),
    (
        "data_analyst",
        (
            "data analyst",
            "business intelligence",
            "bi analyst",
            "power bi",
            "tableau",
            "reporting analyst",
        ),
    ),
    (
        "desktop_support",
        (
            "desktop support",
            "euc",
            "endpoint engineer",
            "field service",
            "desktop engineer",
            "workspace engineer",
        ),
    ),
    (
        "it_administration",
        (
            "system administrator",
            "systems administrator",
            "it administrator",
            "sysadmin",
            "network administrator",
            "windows server",
        ),
    ),
    (
        "it_support",
        (
            "it support",
            "helpdesk",
            "help desk",
            "service desk",
            "technical support",
            "support engineer",
            "1st line",
            "2nd line",
            "first line",
            "second line",
        ),
    ),
)

_SKILLS = (
    ("active directory", "Active Directory"),
    ("microsoft 365", "Microsoft 365"),
    ("m365", "Microsoft 365"),
    ("intune", "Intune"),
    ("azure", "Azure"),
    ("windows", "Windows"),
    ("powershell", "PowerShell"),
    ("python", "Python"),
    ("sql", "SQL"),
    ("excel", "Excel"),
    ("power bi", "Power BI"),
    ("tableau", "Tableau"),
    ("airflow", "Airflow"),
    ("dbt", "dbt"),
    ("spark", "Spark"),
    ("kubernetes", "Kubernetes"),
    ("docker", "Docker"),
    ("aws", "AWS"),
    ("gcp", "GCP"),
    ("linux", "Linux"),
    ("networking", "Networking"),
    ("tcp/ip", "TCP/IP"),
    ("dns", "DNS"),
    ("dhcp", "DHCP"),
    ("vpn", "VPN"),
    ("jira", "Jira"),
    ("servicenow", "ServiceNow"),
    ("itil", "ITIL"),
    ("sccm", "SCCM"),
    ("vmware", "VMware"),
    ("citrix", "Citrix"),
)


def _contains(text: str, phrase: str) -> bool:
    normalized = phrase.lower().replace("-", "[- ]")
    return re.search(rf"(?<![a-z0-9]){normalized}(?![a-z0-9])", text) is not None


def classify_job_category(title: str | None, description: str | None) -> str:
    title_text = (title or "").lower()
    combined = f"{title_text} {description or ''}".lower()
    for category, signals in _CATEGORY_SIGNALS:
        if any(_contains(title_text, signal) for signal in signals):
            return category
    for category, signals in _CATEGORY_SIGNALS:
        if any(_contains(combined, signal) for signal in signals):
            return category
    return "other"


def category_label(category: str) -> str:
    return CATEGORY_LABELS.get(category, CATEGORY_LABELS["other"])


def extract_skills(title: str | None, description: str | None) -> list[str]:
    text = f"{title or ''} {description or ''}".lower()
    skills: list[str] = []
    for phrase, label in _SKILLS:
        if _contains(text, phrase) and label not in skills:
            skills.append(label)
    return skills[:12]


CATEGORY_GROUP_LABELS = {
    "technology": "Technology and IT",
    "software_development": "Software Development",
    "cybersecurity": "Cybersecurity",
    "data_analytics": "Data and Analytics",
    "artificial_intelligence": "Artificial Intelligence",
    "it_support_infrastructure": "IT Support and Infrastructure",
    "engineering": "Engineering",
    "finance": "Finance and Accounting",
    "banking_insurance": "Banking and Insurance",
    "healthcare": "Healthcare and Medical",
    "administration": "Business Administration",
    "human_resources": "Human Resources",
    "sales": "Sales",
    "marketing": "Marketing",
    "customer_service": "Customer Service",
    "operations": "Operations",
    "logistics_supply_chain": "Logistics and Supply Chain",
    "manufacturing": "Manufacturing",
    "education": "Education",
    "hospitality_tourism": "Hospitality and Tourism",
    "construction": "Construction",
    "legal": "Legal",
    "creative_media": "Creative and Media",
    "research": "Research",
    "agriculture": "Agriculture",
    "government_public": "Government and Public Sector",
    "other": "Other",
}

_CATEGORY_GROUP_SIGNALS = (
    (
        "cybersecurity",
        (
            "cybersecurity",
            "cyber security",
            "information security",
            "security engineer",
            "security analyst",
            "soc analyst",
            "penetration tester",
            "pen tester",
            "threat intelligence",
        ),
    ),
    (
        "artificial_intelligence",
        (
            "artificial intelligence",
            "machine learning",
            "data scientist",
            "ai engineer",
            "deep learning",
            "computer vision",
            "natural language processing",
            "nlp engineer",
            "ml engineer",
        ),
    ),
    (
        "software_development",
        (
            "software engineer",
            "software developer",
            "frontend",
            "front end",
            "backend",
            "back end",
            "full stack",
            "fullstack",
            "mobile developer",
            "ios developer",
            "android developer",
            "qa engineer",
            "test engineer",
            "devops",
            "developer",
        ),
    ),
    (
        "technology",
        (
            "cloud engineer",
            "platform engineer",
            "solutions architect",
            "systems architect",
            "it project manager",
            "technical lead",
            "engineering manager",
        ),
    ),
    (
        "engineering",
        (
            "mechanical engineer",
            "electrical engineer",
            "aerospace engineer",
            "manufacturing engineer",
            "hardware engineer",
            "systems engineer",
            "design engineer",
            "process engineer",
            "quality engineer",
            "civil engineer",
        ),
    ),
    (
        "finance",
        (
            "finance",
            "financial",
            "accounting",
            "accountant",
            "tax",
            "audit",
            "treasury",
            "controller",
        ),
    ),
    (
        "banking_insurance",
        (
            "banking",
            "bank",
            "insurance",
            "underwriting",
            "credit risk",
            "claims",
            "investment",
            "asset management",
        ),
    ),
    (
        "healthcare",
        (
            "healthcare",
            "clinical",
            "medical",
            "nurse",
            "pharma",
            "patient",
            "therapist",
        ),
    ),
    (
        "administration",
        (
            "office manager",
            "executive assistant",
            "administrative assistant",
            "administration",
            "compliance",
            "receptionist",
        ),
    ),
    (
        "human_resources",
        (
            "human resources",
            " hr ",
            "people operations",
            "recruiter",
            "talent acquisition",
            "people partner",
        ),
    ),
    (
        "sales",
        (
            "sales",
            "account executive",
            "business development",
            "partnership",
            "sales manager",
        ),
    ),
    (
        "marketing",
        (
            "marketing",
            "growth",
            "brand",
            "communications",
            "seo",
            "social media",
            "content strategist",
        ),
    ),
    (
        "customer_service",
        (
            "customer service",
            "customer support",
            "customer care",
            "support agent",
            "call center",
            "contact center",
            "client support",
        ),
    ),
    (
        "operations",
        (
            "operations",
            "operations manager",
            "operations coordinator",
            "business operations",
        ),
    ),
    (
        "logistics_supply_chain",
        (
            "logistics",
            "supply chain",
            "warehouse",
            "procurement",
            "inventory",
            "transport",
            "planning",
        ),
    ),
    (
        "manufacturing",
        (
            "manufacturing",
            "production",
            "maintenance",
            "quality assurance",
            "factory",
            "assembly",
        ),
    ),
    (
        "education",
        (
            "teacher",
            "tutor",
            "lecturer",
            "education",
            "trainer",
            "curriculum",
        ),
    ),
    (
        "hospitality_tourism",
        (
            "hospitality",
            "hotel",
            "tourism",
            "restaurant",
            "travel",
            "guest",
        ),
    ),
    (
        "construction",
        (
            "construction",
            "site engineer",
            "site manager",
            "building",
            "architecture",
        ),
    ),
    (
        "legal",
        (
            "legal",
            "lawyer",
            "counsel",
            "paralegal",
            "contract manager",
            "attorney",
        ),
    ),
    (
        "creative_media",
        (
            "creative",
            "designer",
            "graphic",
            "media",
            "content",
            "video",
            "copywriter",
            "editor",
        ),
    ),
    (
        "research",
        (
            "research",
            "scientist",
            "laboratory",
            "lab ",
            "r&d",
            "principal investigator",
        ),
    ),
    (
        "agriculture",
        (
            "agriculture",
            "farming",
            "agronomy",
            "agricultural",
            "livestock",
        ),
    ),
    (
        "government_public",
        (
            "government",
            "public sector",
            "policy",
            "city council",
            "ministry",
            "public administration",
        ),
    ),
)


def classify_category_group(
    title: str | None, description: str | None
) -> str:
    detailed = classify_job_category(title, description)
    if detailed in {
        "it_support",
        "desktop_support",
        "it_administration",
        "microsoft_365_intune",
    }:
        return "it_support_infrastructure"
    if detailed in {"data_analyst", "data_engineer"}:
        return "data_analytics"

    title_text = (title or "").lower()
    combined = f"{title_text} {description or ''}".lower()
    for group, signals in _CATEGORY_GROUP_SIGNALS:
        if any(_contains(title_text, signal) for signal in signals):
            return group
    for group, signals in _CATEGORY_GROUP_SIGNALS:
        if any(_contains(combined, signal) for signal in signals):
            return group
    return "other"


def category_group_label(group: str) -> str:
    return CATEGORY_GROUP_LABELS.get(group, CATEGORY_GROUP_LABELS["other"])


EXPERIENCE_LEVEL_LABELS = {
    "internship": "Internship",
    "entry": "Entry-level",
    "junior": "Junior",
    "mid": "Mid-level",
    "senior": "Senior",
    "lead": "Lead",
    "management": "Management",
    "unspecified": "Not specified",
}

_EXPERIENCE_SIGNALS = (
    ("internship", ("intern", "internship", "working student", "werkstudent", "praktik")),
    ("junior", ("junior", "jr.")),
    ("entry", ("entry level", "entry-level", "graduate", "trainee", "apprentice", "ausbildung")),
    ("management", ("manager", "director", "head of", "vp ", "vice president", "chief", "c-level")),
    ("lead", ("lead", "principal", "staff", "team lead", "tech lead")),
    ("senior", ("senior", "sr.")),
    ("mid", ("mid-level", "mid level", "intermediate")),
)


def classify_experience_level(title: str | None, description: str | None) -> str:
    title_text = (title or "").lower()
    combined = f"{title_text} {description or ''}".lower()
    for level, signals in _EXPERIENCE_SIGNALS:
        if any(_contains(title_text, signal) for signal in signals):
            return level
    for level, signals in _EXPERIENCE_SIGNALS:
        if any(_contains(combined, signal) for signal in signals):
            return level
    return "unspecified"


def experience_level_label(level: str) -> str:
    return EXPERIENCE_LEVEL_LABELS.get(level, EXPERIENCE_LEVEL_LABELS["unspecified"])


def detect_job_flags(
    title: str | None, description: str | None
) -> dict[str, object]:
    text = f"{title or ''} {description or ''}".lower()

    def has_any(*phrases: str) -> bool:
        return any(_contains(text, phrase) for phrase in phrases)

    visa_negative = has_any(
        "no visa sponsorship",
        "unable to sponsor",
        "cannot sponsor",
        "without visa sponsorship",
    )
    visa_positive = has_any(
        "visa sponsorship",
        "sponsorship available",
        "we sponsor visas",
        "visa support",
        "sponsorship provided",
    )
    relocation_negative = has_any(
        "no relocation", "without relocation support"
    )
    relocation_positive = has_any(
        "relocation support",
        "relocation assistance",
        "relocation package",
        "relocation bonus",
        "relocation allowance",
    )

    education = None
    for phrase, label in (
        ("phd", "PhD"),
        ("doctorate", "Doctorate"),
        ("master", "Master's degree"),
        ("bachelor", "Bachelor's degree"),
        ("degree in", "Degree"),
        ("diploma", "Diploma"),
        ("apprenticeship", "Apprenticeship"),
    ):
        if _contains(text, phrase):
            education = label
            break

    years_match = re.search(
        r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)\s+"
        r"(?:of\s+)?(?:relevant\s+|professional\s+|work\s+)?experience",
        text,
        re.IGNORECASE,
    )
    min_years = int(years_match.group(1)) if years_match else None
    experience_requirement = (
        f"{min_years}+ years experience" if min_years is not None else None
    )

    return {
        "visa_sponsorship": (
            False if visa_negative else True if visa_positive else None
        ),
        "relocation_assistance": (
            False
            if relocation_negative
            else True
            if relocation_positive
            else None
        ),
        "education_requirement": education,
        "experience_requirement": experience_requirement,
        "experience_min_years": min_years,
    }
