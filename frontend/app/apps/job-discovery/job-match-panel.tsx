"use client";

import { useRef, useState } from "react";
import { SUPPORTED_EXTENSIONS } from "../../lib/resume-ats";
import type {
  JobMatchReport,
  JobSummary,
  MatchRequirementEvidence,
} from "../../lib/job-discovery";

const ACCEPT = SUPPORTED_EXTENSIONS.join(",");

const STATUS_LABELS: Record<string, string> = {
  matched: "Matched",
  supported: "Matched",
  partial: "Partial",
  unverified: "Unverified",
  missing: "Missing",
};

const CATEGORY_LABELS: Record<string, string> = {
  skills: "Skills",
  experience: "Experience",
  responsibilities: "Responsibilities",
  qualifications: "Qualifications",
  achievements: "Achievements",
  communication: "Communication",
  essential: "Essential",
  preferred: "Preferred",
  technical_skills: "Technical skill",
};

interface JobMatchPanelProps {
  job: JobSummary;
  resumeId: string | null;
  resumeFileName: string | null;
  uploading: boolean;
  matching: boolean;
  report: JobMatchReport | null;
  error: string | null;
  errorIsAuth: boolean;
  onClose: () => void;
  onMatch: () => void;
  onUpload: (file: File) => void;
  onForgetResume: () => void;
}

function KeywordColumn({
  title,
  keywords,
  tone,
}: {
  title: string;
  keywords: string[];
  tone: "matched" | "missing" | "partial" | "unverified";
}) {
  const chip =
    tone === "matched"
      ? "bg-success/10 text-success"
      : tone === "partial"
        ? "bg-accent-soft text-accent"
        : tone === "unverified"
          ? "bg-surface-muted text-ink"
          : "bg-surface-muted text-muted";
  return (
    <section className="py-4 first:pt-0 last:pb-0 sm:px-4 sm:py-0 sm:first:pl-0 sm:last:pr-0">
      <h3 className="mb-3 flex items-center justify-between text-sm font-semibold text-ink">
        {title}
        <span className="font-mono text-[11px] font-normal text-muted">
          {keywords.length}
        </span>
      </h3>
      {keywords.length === 0 ? (
        <p className="text-xs text-muted">None detected</p>
      ) : (
        <ul className="flex flex-wrap gap-1.5">
          {keywords.map((keyword) => (
            <li key={keyword} className={`rounded-md px-2 py-1 text-xs ${chip}`}>
              {keyword}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function EvidenceSection({
  requirements,
}: {
  requirements: MatchRequirementEvidence[];
}) {
  if (requirements.length === 0) return null;
  return (
    <details className="group border-b border-line">
      <summary className="flex cursor-pointer items-center justify-between py-4 text-sm font-semibold text-ink marker:content-none">
        Requirement evidence
        <span
          aria-hidden="true"
          className="text-muted transition-transform group-open:rotate-180"
        >
          ▾
        </span>
      </summary>
      <div className="space-y-4 pb-5">
        {requirements.map((requirement, index) => (
          <div key={`${requirement.term}-${index}`}>
            <p className="text-sm">
              <span className="font-semibold text-ink">
                {requirement.term}
              </span>{" "}
              <span className="text-xs uppercase tracking-wide text-muted">
                {CATEGORY_LABELS[requirement.category] ?? requirement.category} ·{" "}
                {STATUS_LABELS[requirement.status] ?? requirement.status}
                {requirement.mandatory === false ? " · Preferred" : ""}
              </span>
            </p>
            {requirement.detail ? (
              <p className="mt-1 text-xs leading-5 text-muted">
                {requirement.detail}
              </p>
            ) : null}
            {requirement.evidence.length > 0 ? (
              <ul className="mt-1.5 space-y-0.5 border-l border-line pl-3 text-xs leading-5 text-muted">
                {requirement.evidence.map((line) => (
                  <li key={line}>“{line}”</li>
                ))}
              </ul>
            ) : (
              <p className="mt-1.5 text-xs text-muted">
                No evidence in the resume.
              </p>
            )}
          </div>
        ))}
      </div>
    </details>
  );
}

function MatchReport({ report }: { report: JobMatchReport }) {
  const scoreTone =
    report.match_score >= 75
      ? "text-success"
      : report.match_score >= 50
        ? "text-ink"
        : "text-danger";

  return (
    <div>
      <div className="border-b border-line pb-6">
        <div className="flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="ui-eyebrow">Estimated match</p>
            <h3 className="ui-display mt-2 text-3xl text-ink">
              {report.score_label}
            </h3>
            <p className="mt-2 max-w-md text-sm leading-6 text-muted">
              {report.requirement_coverage != null && (
                <>
                  Requirement coverage{" "}
                  <strong className="font-semibold text-ink">
                    {report.requirement_coverage}%
                  </strong>
                  {" · "}Evidence confidence{" "}
                  <strong className="font-semibold text-ink">
                    {report.evidence_confidence ?? 0}%
                  </strong>
                  .{" "}
                </>
              )}
              This is an estimate from your CV and this job description, not
              an employer&apos;s ATS score.
            </p>
          </div>
          <div className="flex items-end gap-2">
            <span className={`ui-display text-7xl leading-none ${scoreTone}`}>
              {report.match_score}
            </span>
            <span className="mb-2 text-xs font-medium text-muted">/ 100</span>
          </div>
        </div>
        <div className="mt-5 flex flex-wrap gap-x-6 gap-y-2 text-sm text-muted">
          <span>
            <strong className="font-semibold text-ink">
              {report.matching_keywords.length}
            </strong>{" "}
            matched keywords
          </span>
          <span>
            <strong className="font-semibold text-ink">
              {report.partial_keywords.length}
            </strong>{" "}
            partial keywords
          </span>
          <span>
            <strong className="font-semibold text-ink">
              {report.unverified_keywords.length}
            </strong>{" "}
            unverified keywords
          </span>
          <span>
            <strong className="font-semibold text-ink">
              {report.missing_keywords.length}
            </strong>{" "}
            missing keywords
          </span>
        </div>
      </div>

      {report.job_description_warning ? (
        <div
          role="alert"
          className="mt-5 border-l-2 border-amber-500 bg-surface-muted px-4 py-3 text-sm leading-6 text-ink-soft"
        >
          {report.job_description_warning}
        </div>
      ) : null}

      {report.match_score === 0 && (
        <p className="mt-5 border-l-2 border-amber-500 bg-surface-muted px-4 py-3 text-sm leading-6 text-ink-soft">
          None of the requirements detected in this job description were found
          in your CV, so the estimated score is 0. Review the requirement
          evidence below to see exactly what was checked.
        </p>
      )}

      {report.score_breakdown.length > 0 && (
        <details className="group border-b border-line">
          <summary className="flex cursor-pointer items-center justify-between py-4 text-sm font-semibold text-ink marker:content-none">
            Score breakdown
            <span
              aria-hidden="true"
              className="text-muted transition-transform group-open:rotate-180"
            >
              ▾
            </span>
          </summary>
          <ul>
            {report.score_breakdown.map((entry) => (
              <li
                key={entry.category}
                className="flex flex-wrap items-baseline justify-between gap-2 py-2.5 text-sm"
              >
                <span className="font-medium text-ink">
                  {CATEGORY_LABELS[entry.category] ?? entry.category}
                </span>
                <span className="text-xs text-muted">
                  {entry.score}% · {entry.supported}/{entry.total} matched
                  {" · "}
                  {entry.partial} partial · {entry.unverified ?? 0} unverified ·{" "}
                  {entry.missing} missing
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}

      <details className="group border-b border-line">
        <summary className="flex cursor-pointer items-center justify-between py-4 text-sm font-semibold text-ink marker:content-none">
          How is this score calculated?
          <span
            aria-hidden="true"
            className="text-muted transition-transform group-open:rotate-180"
          >
            ▾
          </span>
        </summary>
        <p className="pb-4 text-sm leading-6 text-muted">
          Every meaningful requirement in the job description is grouped into
          skills, experience, responsibilities, qualifications, achievements,
          or communication, then checked against the CV. Requirements are
          marked matched, partial, unverified (the term appears without enough
          context), or missing. The estimate combines weighted requirement
          coverage with evidence confidence across those dimensions. It is an
          estimate, not a reproduction of any employer&apos;s ATS.
        </p>
      </details>

      <div className="mt-6 grid gap-0 border-b border-line pb-6 sm:grid-cols-2 sm:divide-x sm:divide-line lg:grid-cols-4">
        <KeywordColumn
          title="Matched"
          keywords={report.matching_keywords}
          tone="matched"
        />
        <KeywordColumn
          title="Partial"
          keywords={report.partial_keywords}
          tone="partial"
        />
        <KeywordColumn
          title="Unverified"
          keywords={report.unverified_keywords}
          tone="unverified"
        />
        <KeywordColumn
          title="Missing"
          keywords={report.missing_keywords}
          tone="missing"
        />
      </div>

      <EvidenceSection requirements={report.requirement_analysis} />

      <section className="border-b border-line py-5">
        <h3 className="text-sm font-semibold text-ink">AI recommendations</h3>
        {report.recommendations ? (
          <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-ink-soft">
            {report.recommendations}
          </p>
        ) : (
          <p className="mt-2 text-sm text-muted">
            No recommendations were returned for this match.
          </p>
        )}
      </section>

      <p className="mt-4 font-mono text-[11px] text-muted">
        Match run {report.run_id.slice(0, 8)}
      </p>
    </div>
  );
}

export function JobMatchPanel({
  job,
  resumeId,
  resumeFileName,
  uploading,
  matching,
  report,
  error,
  errorIsAuth,
  onClose,
  onMatch,
  onUpload,
  onForgetResume,
}: JobMatchPanelProps) {
  const [file, setFile] = useState<File | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const busy = uploading || matching;

  const headline = matching
    ? "Comparing your CV with the full job description"
    : uploading
      ? "Uploading and extracting your CV"
      : "Check how your CV fits this role";

  return (
    <section
      aria-labelledby="job-match-heading"
      className="ui-surface p-5 sm:p-6"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="ui-eyebrow">CV match</p>
          <h2
            id="job-match-heading"
            className="ui-display mt-1 text-2xl text-ink"
          >
            {job.title}
          </h2>
          <p className="mt-1 text-sm text-muted">
            {job.company_name ?? "Company not provided"}
            {job.location_text ? ` · ${job.location_text}` : ""}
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

      {error ? (
        <div
          role="alert"
          className="mt-5 border-l-2 border-danger bg-surface-muted px-4 py-3 text-sm leading-6 text-ink-soft"
        >
          <p>{error}</p>
          {errorIsAuth ? (
            <a
              href="/login?redirect=/apps/job-discovery"
              className="ui-button ui-button-primary mt-3"
            >
              Sign in again
            </a>
          ) : null}
        </div>
      ) : null}

      {busy ? (
        <div className="mt-6 flex items-center gap-3 text-sm text-muted">
          <span
            aria-hidden="true"
            className="h-5 w-5 animate-spin rounded-full border-2 border-line border-t-accent"
          />
          {headline}…
        </div>
      ) : null}

      {!resumeId && !busy && !report ? (
        <div className="mt-6 rounded-xl border border-dashed border-line bg-surface p-4">
          <label
            htmlFor={`job-match-file-${job.job_id}`}
            className="block text-sm font-semibold text-ink"
          >
            Upload your CV to compare
          </label>
          <p className="mt-1 text-xs leading-5 text-muted">
            PDF, DOCX, or TXT. Up to 5 MB. Your CV is stored privately to your
            account and reused for later matches.
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <input
              id={`job-match-file-${job.job_id}`}
              ref={fileInputRef}
              type="file"
              accept={ACCEPT}
              className="sr-only"
              onChange={(event) =>
                setFile(event.target.files?.[0] ?? null)
              }
            />
            <label
              htmlFor={`job-match-file-${job.job_id}`}
              className="ui-button ui-button-secondary cursor-pointer px-3 py-1.5 text-xs"
            >
              {file ? "Replace file" : "Choose file"}
            </label>
            <p className="min-w-0 truncate text-xs text-muted">
              {file?.name ?? "No file selected"}
            </p>
            <button
              type="button"
              disabled={!file}
              onClick={() => {
                if (file) onUpload(file);
              }}
              className="ui-button ui-button-primary px-3 py-1.5 text-xs"
            >
              Upload CV and match
            </button>
          </div>
        </div>
      ) : null}

      {resumeId && !busy && !report ? (
        <div className="mt-6 flex flex-wrap items-center gap-3 rounded-xl border border-line bg-surface-muted px-4 py-3 text-sm">
          <p className="flex-1 text-ink-soft">
            Using your uploaded CV
            {resumeFileName ? (
              <span className="font-medium text-ink"> ({resumeFileName})</span>
            ) : null}
            .
          </p>
          <button
            type="button"
            onClick={onMatch}
            className="ui-button ui-button-primary px-3 py-1.5 text-xs"
          >
            Match my CV
          </button>
          <button
            type="button"
            onClick={onForgetResume}
            className="ui-button ui-button-secondary px-3 py-1.5 text-xs"
          >
            Use a different CV
          </button>
        </div>
      ) : null}

      {report && !busy ? (
        <div className="mt-6">
          <MatchReport report={report} />
          <div className="mt-5 flex flex-wrap gap-3">
            <button
              type="button"
              onClick={onMatch}
              className="ui-button ui-button-secondary px-3 py-1.5 text-xs"
            >
              Run match again
            </button>
            <button
              type="button"
              onClick={onForgetResume}
              className="ui-button ui-button-secondary px-3 py-1.5 text-xs"
            >
              Use a different CV
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
