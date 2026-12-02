"use client";

import type { JobDetail, JobLanguage } from "../../lib/job-discovery";
import {
  formatPublicationDate,
  postedFreshness,
} from "../../lib/job-freshness";

interface JobDetailPanelProps {
  title: string;
  company: string;
  location: string;
  employmentType: string;
  summaryDescription: string;
  language: JobLanguage;
  loading: boolean;
  detail: JobDetail | null;
  error: string | null;
  onClose: () => void;
  onMatch: (() => void) | null;
}

function formatLanguageList(languages: string[]): string {
  return languages.length > 0 ? languages.join(", ") : "Not specified";
}

function workplaceLabel(value: string | null | undefined): string {
  if (!value || value === "unknown") return "Not specified";
  if (value === "onsite") return "On-site";
  if (value === "hybrid") return "Hybrid";
  if (value === "remote") return "Remote";
  return value;
}

export function JobDetailPanel({
  title,
  company,
  location,
  employmentType,
  summaryDescription,
  language,
  loading,
  detail,
  error,
  onClose,
  onMatch,
}: JobDetailPanelProps) {
  const resolvedLanguage = detail?.language ?? language;
  const description = detail?.description ?? summaryDescription;
  const postedAt = formatPublicationDate(detail?.posted_at);
  const providerUpdatedAt = formatPublicationDate(
    detail?.provider_updated_at,
  );
  const firstSeenAt = formatPublicationDate(detail?.first_seen_at);
  const lastChecked = formatPublicationDate(detail?.last_seen_at);
  const expiresAt = formatPublicationDate(detail?.expires_at);
  const applicationUrl = detail?.apply_url ?? detail?.source_url ?? null;

  return (
    <section
      aria-labelledby="job-detail-heading"
      className="ui-surface p-5 sm:p-6"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="ui-eyebrow">Job detail</p>
          <h2
            id="job-detail-heading"
            className="ui-display mt-1 text-2xl text-ink"
          >
            {title}
          </h2>
          <p className="mt-1 text-sm text-muted">
            {company} · {location} · {employmentType}
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="ui-button ui-button-secondary px-3 py-1.5 text-xs"
        >
          Close
        </button>
      </div>

      {loading ? (
        <div className="mt-5 flex items-center gap-3 text-sm text-muted">
          <span
            aria-hidden="true"
            className="h-5 w-5 animate-spin rounded-full border-2 border-line border-t-accent"
          />
          Loading the full job description…
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          className="mt-5 border-l-2 border-danger bg-surface-muted px-4 py-3 text-sm leading-6 text-ink-soft"
        >
          {error}
        </div>
      ) : null}

      <div className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl bg-surface-muted/70 px-3 py-2">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-muted">
            Working language
          </p>
          <p className="mt-1 text-sm font-medium text-ink">
            {resolvedLanguage.working_language}
          </p>
        </div>
        <div className="rounded-xl bg-surface-muted/70 px-3 py-2">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-muted">
            Mandatory
          </p>
          <p className="mt-1 text-sm font-medium text-ink">
            {formatLanguageList(resolvedLanguage.mandatory)}
          </p>
        </div>
        <div className="rounded-xl bg-surface-muted/70 px-3 py-2">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-muted">
            Preferred
          </p>
          <p className="mt-1 text-sm font-medium text-ink">
            {formatLanguageList(resolvedLanguage.preferred)}
          </p>
        </div>
        <div className="rounded-xl bg-surface-muted/70 px-3 py-2">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-muted">
            Optional
          </p>
          <p className="mt-1 text-sm font-medium text-ink">
            {formatLanguageList(resolvedLanguage.optional)}
          </p>
        </div>
      </div>

      {!resolvedLanguage.requirements_specified ? (
        <p className="mt-3 text-xs leading-5 text-muted">
          This listing does not clearly specify language requirements.
          Unspecified requirements are shown as “Not specified”.
        </p>
      ) : null}

      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        {detail?.category_group_label ? (
          <span>Category: {detail.category_group_label}</span>
        ) : detail?.category_label ? (
          <span>Category: {detail.category_label}</span>
        ) : null}
        <span>Workplace: {workplaceLabel(detail?.workplace_type)}</span>
        {detail?.employment_type ? (
          <span>Employment: {detail.employment_type}</span>
        ) : null}
        {detail?.experience_level_label ? (
          <span>Experience: {detail.experience_level_label}</span>
        ) : null}
        {detail?.salary_text ? (
          <span>Salary: {detail.salary_text}</span>
        ) : null}
        {detail?.education_requirement ? (
          <span>Education: {detail.education_requirement}</span>
        ) : null}
        {detail?.experience_requirement ? (
          <span>Experience required: {detail.experience_requirement}</span>
        ) : null}
        {detail?.visa_sponsorship === true ? (
          <span>Visa sponsorship disclosed</span>
        ) : null}
        {detail?.relocation_assistance === true ? (
          <span>Relocation assistance disclosed</span>
        ) : null}
        <span>{postedFreshness(detail?.posted_at)}</span>
        <span>Posted: {postedAt ?? "Date unavailable"}</span>
        {providerUpdatedAt ? (
          <span>Provider updated: {providerUpdatedAt}</span>
        ) : null}
        {firstSeenAt ? <span>First discovered: {firstSeenAt}</span> : null}
        <span>Last checked: {lastChecked ?? "Not available"}</span>
        {expiresAt ? <span>Expires: {expiresAt}</span> : null}
        <span>Status: {detail?.status ?? "unknown"}</span>
      </div>

      {detail?.skills && detail.skills.length > 0 ? (
        <div className="mt-4">
          <h3 className="text-sm font-semibold text-ink">Skills detected</h3>
          <ul className="mt-2 flex flex-wrap gap-1.5">
            {detail.skills.map((skill) => (
              <li
                key={skill}
                className="rounded-md bg-surface-muted px-2 py-1 text-xs text-ink-soft"
              >
                {skill}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="mt-5 border-t border-line pt-5">
        <h3 className="text-sm font-semibold text-ink">Job description</h3>
        <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-ink-soft">
          {description || "No description provided."}
        </p>
      </div>

      <div className="mt-5 flex flex-wrap gap-2">
        {onMatch ? (
          <button
            type="button"
            onClick={onMatch}
            className="ui-button ui-button-primary px-3 py-1.5 text-xs"
          >
            Match my CV
          </button>
        ) : null}
        {applicationUrl ? (
          <a
            href={applicationUrl}
            target="_blank"
            rel="noreferrer"
            className="ui-button ui-button-secondary px-3 py-1.5 text-xs"
          >
            View original application
          </a>
        ) : null}
      </div>
    </section>
  );
}
