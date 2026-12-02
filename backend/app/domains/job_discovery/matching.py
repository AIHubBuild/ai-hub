"""Job Discovery CV-to-job matching.

This reuses the Resume ATS evidence-based matcher and the existing
``resume_ats/ats_analysis`` AI prompt, but intentionally does not run the
tailoring/cover-letter workflow. Reports are computed on request and are
not persisted to a domain table; execution metadata is still recorded by
``ai_core`` as a workflow run.
"""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from app.ai_core import (
    AICore,
    DomainNotConfiguredError,
    PromptNotFoundError,
    ProviderNotConfiguredError,
    WorkflowNotFoundError,
)
from app.ai_core.prompts import PromptRegistry
from app.ai_core.providers.openai import ProviderError
from app.domains.job_discovery import read_models
from app.domains.resume_ats import service as resume_service
from app.domains.resume_ats.job_description import (
    describe_warning,
    strip_boilerplate,
)
from app.domains.resume_ats.matching import analyze_job_match
from app.domains.resume_ats.workflow import (
    ChatClient,
    make_analysis_node,
    result_from_state,
)

JOB_MATCH_WORKFLOW_ID = "job_discovery/cv_job_match"
JOB_MATCH_DOMAIN = "job_discovery"
JOB_MATCH_PROMPT_ID = "resume_ats/ats_analysis"


class JobNotFoundError(KeyError):
    """No active job posting exists under the requested id."""


class JobMatchProviderNotAvailableError(RuntimeError):
    """The AI provider or matching workflow is not configured."""


class JobMatchProviderUnavailableError(RuntimeError):
    """The AI provider failed during a match run."""


def build_job_match_workflow(
    client: ChatClient, prompts: PromptRegistry
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Build a lightweight workflow: deterministic match + AI review.

    The deterministic matcher owns the score and keyword/evidence lists;
    the reused AI analysis node only produces recommendations.
    """
    analysis_node = make_analysis_node(client, prompts)

    def workflow(state: dict[str, Any]) -> dict[str, Any]:
        description = state["job_description"]
        cleaned = strip_boilerplate(description)
        analysis = analyze_job_match(state["resume_text"], cleaned)
        analysis_state: dict[str, Any] = {
            **state,
            "cleaned_job_description": cleaned,
            "job_description_warning": describe_warning(
                description, cleaned
            ),
            "match_score": analysis.estimated_score,
            "score_label": analysis.score_label,
            "requirement_coverage": analysis.requirement_coverage,
            "evidence_confidence": analysis.evidence_confidence,
            "matching_keywords": analysis.supported_terms,
            "partial_keywords": analysis.partial_terms,
            "unverified_keywords": analysis.unverified_terms,
            "missing_keywords": analysis.missing_terms,
            "requirement_evidence": analysis.requirement_evidence,
            "score_breakdown": [
                {
                    "category": entry.category,
                    "weight": entry.weight,
                    "total": entry.total,
                    "supported": entry.supported,
                    "partial": entry.partial,
                    "unverified": entry.unverified,
                    "missing": entry.missing,
                    "score": entry.score,
                }
                for entry in analysis.breakdown
            ],
        }
        analysis_state.update(analysis_node(analysis_state))
        return analysis_state

    return workflow


def wire_job_discovery_matching(ai_core: AICore) -> None:
    """Register the lightweight matching workflow when a provider exists."""
    try:
        client = ai_core.llm_factory.get_client("resume_ats")
    except (DomainNotConfiguredError, ProviderNotConfiguredError):
        return

    ai_core.workflows.register(
        JOB_MATCH_WORKFLOW_ID,
        build_job_match_workflow(client, ai_core.prompts),
    )


def match_job(
    ai_core: AICore,
    session: Session,
    *,
    job_id: str,
    resume_id: str,
    user_id: str,
    style_notes: str | None = None,
) -> dict[str, Any]:
    """Compare a user-owned resume with an active job posting.

    The job is platform-shared (not user-owned), so ownership validation
    here means the posting exists and is active. Resume access is scoped
    to the requesting user by the existing Resume ATS service.
    """
    row = read_models.get_job(session, job_id)
    if row is None:
        raise JobNotFoundError(job_id)
    job, company_name = row
    if job.status != "active":
        raise JobNotFoundError(job_id)

    resume = resume_service.get_resume(session, resume_id, user_id)

    versions = ai_core.prompts.list_versions(JOB_MATCH_PROMPT_ID)
    prompt_version = versions[-1] if versions else None
    try:
        run = ai_core.workflows.run(
            JOB_MATCH_WORKFLOW_ID,
            {
                "resume_text": resume.extracted_text,
                "job_description": job.description,
                "style_notes": style_notes,
            },
            user_id=user_id,
            domain=JOB_MATCH_DOMAIN,
            prompt_id=JOB_MATCH_PROMPT_ID,
            prompt_version=prompt_version,
        )
    except (WorkflowNotFoundError, PromptNotFoundError) as exc:
        raise JobMatchProviderNotAvailableError(
            "The AI provider is not configured. Set AI_API_KEY (or "
            "DEEPSEEK_API_KEY) in the environment or .env file to enable "
            "CV-to-job matching."
        ) from exc
    except ProviderError as exc:
        raise JobMatchProviderUnavailableError(
            f"The AI provider failed while matching the CV: {exc}"
        ) from exc

    result = result_from_state(run.output_state)
    return {
        "job": {
            "job_id": job.id,
            "title": job.title,
            "company_name": company_name,
            "status": job.status,
        },
        "resume_id": resume.id,
        "run_id": run.run_id,
        "match_score": result.ats_score,
        "score_label": result.score_label,
        "requirement_coverage": result.requirement_coverage,
        "evidence_confidence": result.evidence_confidence,
        "matching_keywords": result.matching_keywords,
        "partial_keywords": result.partial_keywords,
        "unverified_keywords": result.unverified_keywords,
        "missing_keywords": result.missing_keywords,
        "requirement_analysis": [
            item.model_dump()
            for item in (result.requirement_analysis or [])
        ],
        "score_breakdown": result.score_breakdown or [],
        "job_description_warning": result.job_description_warning,
        "recommendations": result.improvement_suggestions,
    }
