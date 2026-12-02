"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { CountrySelect } from "../../components/country-select";
import { useAuth } from "../../components/auth/auth-provider";
import { ApiError } from "../../lib/api";
import { uploadResume } from "../../lib/resume-ats";
import {
  fetchJob,
  fetchJobs,
  matchResumeToJob,
  type JobDetail,
  type JobLanguage,
  type JobMatchReport,
  type JobSummary,
  type LanguageStatus,
  type RemoteScope,
  type WorkplaceFilter,
} from "../../lib/job-discovery";
import { countryNameFromCode } from "../../lib/countries";
import {
  formatPublicationDate,
  postedFreshness,
} from "../../lib/job-freshness";
import { JobDetailPanel } from "./job-detail-panel";
import { JobMatchPanel } from "./job-match-panel";
import { jobDiscoveryState } from "./job-discovery-state";

function SearchIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <circle cx="8.75" cy="8.75" r="5.25" />
      <path d="m12.6 12.6 4 4" />
    </svg>
  );
}

function BookmarkIcon({
  filled,
  className = "h-4 w-4",
}: {
  filled: boolean;
  className?: string;
}) {
  return (
    <svg
      className={className}
      viewBox="0 0 20 20"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M5 3.5h10v13l-5-3.5-5 3.5v-13Z" />
    </svg>
  );
}

function LocationIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M16.5 8.25c0 4.25-6.5 8.25-6.5 8.25s-6.5-4-6.5-8.25a6.5 6.5 0 1 1 13 0Z" />
      <circle cx="10" cy="8.25" r="2.1" />
    </svg>
  );
}

function LoadingCard() {
  return (
    <div className="ui-surface animate-pulse p-6" aria-hidden="true">
      <div className="h-4 w-24 rounded bg-surface-muted" />
      <div className="mt-5 h-7 w-3/4 rounded bg-surface-muted" />
      <div className="mt-2 h-4 w-2/5 rounded bg-surface-muted" />
      <div className="mt-6 space-y-2">
        <div className="h-3 w-full rounded bg-surface-muted" />
        <div className="h-3 w-11/12 rounded bg-surface-muted" />
        <div className="h-3 w-3/4 rounded bg-surface-muted" />
      </div>
      <div className="mt-6 flex gap-2">
        <div className="h-6 w-16 rounded-full bg-surface-muted" />
        <div className="h-6 w-20 rounded-full bg-surface-muted" />
      </div>
    </div>
  );
}

interface DisplayJob {
  key: string;
  jobId: string;
  title: string;
  company: string;
  location: string;
  employmentType: string;
  description: string;
  tags: string[];
  workplaceType: string;
  applicationUrl: string;
  language: JobLanguage;
  postedAt: string | null;
  lastSeenAt: string | null;
  sourceUrl: string;
  categoryLabel: string;
  experienceLevelLabel: string;
  salaryText: string | null;
  countryName: string | null;
  skills: string[];
}

function displayFromSummary(job: JobSummary): DisplayJob {
  const tags = [job.department, job.workplace_type, job.employment_type].filter(
    (tag): tag is string => Boolean(tag && tag.trim()),
  );
  return {
    key: job.job_id,
    jobId: job.job_id,
    title: job.title,
    company: job.company_name ?? "Company not provided",
    location:
      job.location_text ||
      [job.city, job.country_code].filter(Boolean).join(", ") ||
      "Location not provided",
    employmentType: job.employment_type ?? "Employment type not specified",
    description: job.description_snippet,
    tags,
    workplaceType: workplaceLabel(job.workplace_type),
    applicationUrl: job.apply_url || job.source_url,
    language: job.language,
    postedAt: job.posted_at,
    lastSeenAt: job.last_seen_at,
    sourceUrl: job.source_url,
    categoryLabel: job.category_label,
    experienceLevelLabel: job.experience_level_label,
    salaryText: job.salary_text,
    countryName: job.country_code
      ? countryNameFromCode(job.country_code) || job.country_code
      : null,
    skills: job.skills,
  };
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

function JobCard({
  job,
  saved,
  onToggleSave,
  onMatch,
  onViewDetails,
  matching,
}: {
  job: DisplayJob;
  saved: boolean;
  onToggleSave: (key: string) => void;
  onMatch: (() => void) | null;
  onViewDetails: () => void;
  matching: boolean;
}) {
  return (
    <article className="ui-surface flex h-full flex-col p-5 transition duration-200 hover:-translate-y-0.5 hover:ring-1 hover:ring-ink/15 sm:p-6">
      <div className="flex items-start justify-between gap-3">
        <span className="inline-flex items-center rounded-full border border-line px-2.5 py-1 text-[11px] font-medium text-muted">
          Active job listing
        </span>
        <button
          type="button"
          onClick={() => onToggleSave(job.key)}
          aria-pressed={saved}
          aria-label={
            saved ? `Remove ${job.title} from saved jobs` : `Save ${job.title}`
          }
          className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full border transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent ${
            saved
              ? "border-accent bg-accent-soft text-accent"
              : "border-line bg-transparent text-muted hover:border-ink-soft hover:text-ink"
          }`}
        >
          <BookmarkIcon filled={saved} />
        </button>
      </div>

      <h3 className="ui-display mt-5 text-2xl leading-tight text-ink">
        {job.title}
      </h3>
      <p className="mt-1.5 text-sm font-medium text-ink-soft">{job.company}</p>

      <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted">
        <span className="inline-flex items-center gap-1.5">
          <LocationIcon className="h-3.5 w-3.5" />
          {job.location}
        </span>
        <span aria-hidden="true" className="h-3 w-px bg-line" />
        <span>{job.employmentType}</span>
        <span aria-hidden="true" className="h-3 w-px bg-line" />
        <span>Workplace: {job.workplaceType}</span>
      </div>

      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
        <span>{job.countryName ?? "Country not specified"}</span>
        <span>{job.categoryLabel}</span>
        <span>{job.experienceLevelLabel}</span>
        {job.salaryText ? <span>{job.salaryText}</span> : null}
        <span>
          {postedFreshness(job.postedAt)}
          {formatPublicationDate(job.postedAt)
            ? ` · ${formatPublicationDate(job.postedAt)}`
            : ""}
        </span>
        {formatPublicationDate(job.lastSeenAt) ? (
          <span>Last checked {formatPublicationDate(job.lastSeenAt)}</span>
        ) : null}
      </div>

      <p className="mt-4 flex-1 text-sm leading-6 text-muted">
        {job.description}
      </p>

      {job.tags.length > 0 && (
        <ul className="mt-5 flex list-none flex-wrap gap-2" aria-label="Details">
          {job.tags.map((tag) => (
            <li
              key={tag}
              className="rounded-full bg-surface-muted px-2.5 py-1 text-[11px] font-medium text-ink-soft"
            >
              {tag}
            </li>
          ))}
        </ul>
      )}

      <dl className="mt-4 grid gap-2 rounded-xl bg-surface-muted/60 px-3 py-2 text-[11px] leading-4 text-muted sm:grid-cols-3">
        <div>
          <dt className="font-semibold text-ink-soft">Working language</dt>
          <dd>{job.language.working_language}</dd>
        </div>
        <div>
          <dt className="font-semibold text-ink-soft">Mandatory</dt>
          <dd>{formatLanguageList(job.language.mandatory)}</dd>
        </div>
        <div>
          <dt className="font-semibold text-ink-soft">Preferred</dt>
          <dd>{formatLanguageList(job.language.preferred)}</dd>
        </div>
      </dl>

      <div className="mt-6 flex flex-wrap items-end justify-between gap-4 border-t border-line pt-5">
        <div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={onViewDetails}
              className="ui-button ui-button-secondary px-3 py-1.5 text-xs"
            >
              View details
            </button>
            <button
              type="button"
              disabled={matching}
              onClick={onMatch ?? undefined}
              className="ui-button ui-button-primary px-3 py-1.5 text-xs"
            >
              {matching ? "Matching…" : "Match my CV"}
            </button>
            <a
              href={job.applicationUrl}
              target="_blank"
              rel="noreferrer"
              className="ui-button ui-button-secondary px-3 py-1.5 text-xs"
            >
              Apply on employer site
            </a>
          </div>
          <p className="mt-2 max-w-[15rem] text-[11px] leading-4 text-muted">
            Compares this full listing with your uploaded CV.
          </p>
        </div>
        <span className="text-right text-[11px] leading-4 text-muted">
          Live listing
        </span>
      </div>
    </article>
  );
}

const LANGUAGE_OPTIONS = [
  { value: "english", label: "English" },
  { value: "german", label: "German" },
  { value: "french", label: "French" },
  { value: "spanish", label: "Spanish" },
  { value: "portuguese", label: "Portuguese" },
  { value: "italian", label: "Italian" },
  { value: "dutch", label: "Dutch" },
  { value: "arabic", label: "Arabic" },
  { value: "chinese", label: "Chinese" },
  { value: "japanese", label: "Japanese" },
] as const;

const CATEGORY_OPTIONS = [
  { value: "technology", label: "Technology and IT" },
  { value: "software_development", label: "Software Development" },
  { value: "cybersecurity", label: "Cybersecurity" },
  { value: "data_analytics", label: "Data and Analytics" },
  { value: "artificial_intelligence", label: "Artificial Intelligence" },
  { value: "it_support_infrastructure", label: "IT Support and Infrastructure" },
  { value: "engineering", label: "Engineering" },
  { value: "finance", label: "Finance and Accounting" },
  { value: "banking_insurance", label: "Banking and Insurance" },
  { value: "healthcare", label: "Healthcare and Medical" },
  { value: "administration", label: "Business Administration" },
  { value: "human_resources", label: "Human Resources" },
  { value: "sales", label: "Sales" },
  { value: "marketing", label: "Marketing" },
  { value: "customer_service", label: "Customer Service" },
  { value: "operations", label: "Operations" },
  { value: "logistics_supply_chain", label: "Logistics and Supply Chain" },
  { value: "manufacturing", label: "Manufacturing" },
  { value: "education", label: "Education" },
  { value: "hospitality_tourism", label: "Hospitality and Tourism" },
  { value: "construction", label: "Construction" },
  { value: "legal", label: "Legal" },
  { value: "creative_media", label: "Creative and Media" },
  { value: "research", label: "Research" },
  { value: "agriculture", label: "Agriculture" },
  { value: "government_public", label: "Government and Public Sector" },
  { value: "other", label: "Other" },
] as const;

const WORKPLACE_OPTIONS = [
  { value: "onsite", label: "On-site" },
  { value: "remote", label: "Remote" },
  { value: "hybrid", label: "Hybrid" },
  { value: "unknown", label: "Not specified / unknown" },
] as const;

const EXPERIENCE_OPTIONS = [
  { value: "internship", label: "Internship" },
  { value: "entry", label: "Entry-level" },
  { value: "junior", label: "Junior" },
  { value: "mid", label: "Mid-level" },
  { value: "senior", label: "Senior" },
  { value: "lead", label: "Lead" },
  { value: "management", label: "Management" },
  { value: "unspecified", label: "Not specified" },
] as const;

type DatePreset =
  | "all"
  | "24h"
  | "3d"
  | "7d"
  | "14d"
  | "30d"
  | "custom";

interface JobFiltersState {
  query: string;
  countries: string[];
  city: string;
  region: string;
  languages: string[];
  languageStatus: LanguageStatus;
  employmentType: string;
  workplaceTypes: WorkplaceFilter[];
  remoteScope: RemoteScope | "";
  categories: string[];
  experienceLevel: string;
  datePreset: DatePreset;
  customFrom: string;
  customTo: string;
  sort: "newest" | "posted";
  hasSalary: boolean;
  visaSponsorship: boolean;
  relocationAssistance: boolean;
  educationRequirement: string;
  experienceRequirement: string;
}

const DEFAULT_FILTERS: JobFiltersState = {
  query: "",
  countries: [],
  city: "",
  region: "",
  languages: [],
  languageStatus: "any",
  employmentType: "",
  workplaceTypes: [],
  remoteScope: "",
  categories: [],
  experienceLevel: "",
  datePreset: "7d",
  customFrom: "",
  customTo: "",
  sort: "posted",
  hasSalary: false,
  visaSponsorship: false,
  relocationAssistance: false,
  educationRequirement: "",
  experienceRequirement: "",
};

function dateBounds(filters: JobFiltersState): {
  postedAfter?: string;
  postedBefore?: string;
} {
  if (filters.datePreset === "custom") {
    const after = filters.customFrom
      ? new Date(`${filters.customFrom}T00:00:00.000Z`).toISOString()
      : undefined;
    const before = filters.customTo
      ? new Date(`${filters.customTo}T23:59:59.999Z`).toISOString()
      : undefined;
    return { postedAfter: after, postedBefore: before };
  }
  if (filters.datePreset === "all") {
    return {};
  }
  const now = new Date();
  const hours =
    filters.datePreset === "24h"
      ? 24
      : filters.datePreset === "3d"
        ? 72
        : filters.datePreset === "7d"
          ? 24 * 7
          : filters.datePreset === "14d"
            ? 24 * 14
            : 24 * 30;
  return {
    postedAfter: new Date(now.getTime() - hours * 3_600_000).toISOString(),
  };
}

function preferenceStorageKey(userId: string) {
  return `aihub.job-discovery.preferences.${userId}`;
}

function resumeStorageKey(userId: string) {
  return `aihub.job-discovery.resume.${userId}`;
}

export function JobDiscoveryWorkspace() {
  const { session, loading: authLoading } = useAuth();
  const userId = session?.user.id ?? null;

  const [filters, setFilters] = useState<JobFiltersState>(DEFAULT_FILTERS);
  const [activeFilters, setActiveFilters] =
    useState<JobFiltersState>(DEFAULT_FILTERS);
  const [countryPicker, setCountryPicker] = useState("");
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(0);
  const [hasSearched, setHasSearched] = useState(false);
  const [savedJobs, setSavedJobs] = useState<Set<string>>(new Set());
  const [preferenceNotice, setPreferenceNotice] = useState<string | null>(null);

  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [jobsReloadToken, setJobsReloadToken] = useState(0);

  const [resumeId, setResumeId] = useState<string | null>(null);
  const [resumeFileName, setResumeFileName] = useState<string | null>(null);

  const [selectedJob, setSelectedJob] = useState<JobSummary | null>(null);
  const [matchReport, setMatchReport] = useState<JobMatchReport | null>(null);
  const [matchError, setMatchError] = useState<string | null>(null);
  const [matchErrorIsAuth, setMatchErrorIsAuth] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [matching, setMatching] = useState(false);

  const [detailJob, setDetailJob] = useState<DisplayJob | null>(null);
  const [detailData, setDetailData] = useState<JobDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const panelRef = useRef<HTMLDivElement>(null);
  const detailRef = useRef<HTMLDivElement>(null);
  const detailRequestRef = useRef(0);

  useEffect(() => {
    let active = true;
    const load = async () => {
      await Promise.resolve();
      if (!active) return;
      if (!userId) {
        setResumeId(null);
        setResumeFileName(null);
        return;
      }
      try {
        const raw = window.localStorage.getItem(resumeStorageKey(userId));
        if (!raw) {
          setResumeId(null);
          setResumeFileName(null);
          return;
        }
        const parsed = JSON.parse(raw) as {
          resume_id?: unknown;
          file_name?: unknown;
        };
        setResumeId(
          typeof parsed.resume_id === "string" ? parsed.resume_id : null,
        );
        setResumeFileName(
          typeof parsed.file_name === "string" ? parsed.file_name : null,
        );
      } catch {
        setResumeId(null);
        setResumeFileName(null);
      }
    };
    void load();
    return () => {
      active = false;
    };
  }, [userId]);

  useEffect(() => {
    let active = true;
    const load = async () => {
      await Promise.resolve();
      if (!active) return;
      if (!userId) return;
      try {
        const raw = window.localStorage.getItem(
          preferenceStorageKey(userId),
        );
        if (!raw) return;
        const parsed = JSON.parse(raw) as Partial<JobFiltersState>;
        const allowedDatePresets: DatePreset[] = [
          "all",
          "24h",
          "3d",
          "7d",
          "14d",
          "30d",
          "custom",
        ];
        const merged: JobFiltersState = {
          ...DEFAULT_FILTERS,
          ...parsed,
          countries: Array.isArray(parsed.countries) ? parsed.countries : [],
          languages: Array.isArray(parsed.languages) ? parsed.languages : [],
          workplaceTypes: Array.isArray(parsed.workplaceTypes)
            ? parsed.workplaceTypes
            : [],
          categories: Array.isArray(parsed.categories) ? parsed.categories : [],
          datePreset: allowedDatePresets.includes(
            parsed.datePreset as DatePreset,
          )
            ? (parsed.datePreset as DatePreset)
            : DEFAULT_FILTERS.datePreset,
          sort:
            parsed.sort === "newest" || parsed.sort === "posted"
              ? parsed.sort
              : DEFAULT_FILTERS.sort,
        };
        setFilters(merged);
        setActiveFilters(merged);
      } catch {
        // Ignore malformed local preferences.
      }
    };
    void load();
    return () => {
      active = false;
    };
  }, [userId]);

  useEffect(() => {
    let active = true;
    const load = async () => {
      await Promise.resolve();
      if (!active) return;
      if (authLoading) return;
      if (session === null) {
        setJobs([]);
        setJobsError(null);
        setJobsLoading(false);
        return;
      }

      setJobsLoading(true);
      setJobsError(null);
      try {
        const bounds = dateBounds(activeFilters);
        const data = await fetchJobs({
          query: activeFilters.query,
          countryCodes: activeFilters.countries,
          city: activeFilters.city,
          region: activeFilters.region,
          languages: activeFilters.languages,
          languageStatus: activeFilters.languageStatus,
          employmentType: activeFilters.employmentType,
          workplaceTypes: activeFilters.workplaceTypes,
          remoteScope: activeFilters.remoteScope || undefined,
          categories: activeFilters.categories,
          experienceLevel: activeFilters.experienceLevel,
          hasSalary: activeFilters.hasSalary || undefined,
          visaSponsorship: activeFilters.visaSponsorship || undefined,
          relocationAssistance:
            activeFilters.relocationAssistance || undefined,
          educationRequirement: activeFilters.educationRequirement,
          experienceRequirement: activeFilters.experienceRequirement,
          postedAfter: bounds.postedAfter,
          postedBefore: bounds.postedBefore,
          sort: activeFilters.sort,
          page,
        });
        if (!active) return;
        setJobs(data.items);
        setTotalPages(data.total_pages);
      } catch (caught) {
        if (!active) return;
        setJobs([]);
        setJobsError(
          caught instanceof ApiError
            ? caught.message
            : "Job opportunities could not be loaded.",
        );
      } finally {
        if (active) setJobsLoading(false);
      }
    };
    void load();
    return () => {
      active = false;
    };
  }, [
    authLoading,
    session,
    activeFilters,
    page,
    jobsReloadToken,
  ]);

  const displayJobs = jobs.map(displayFromSummary);
  const viewState = jobDiscoveryState({
    loading: jobsLoading,
    error: jobsError,
    jobs: displayJobs,
  });
  const filtersActive =
    JSON.stringify(activeFilters) !== JSON.stringify(DEFAULT_FILTERS);

  function handleSearch(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setActiveFilters({ ...filters, query: filters.query.trim() });
    setPage(1);
    setHasSearched(true);
    setPreferenceNotice(null);
  }

  function resetSearch() {
    setFilters(DEFAULT_FILTERS);
    setActiveFilters(DEFAULT_FILTERS);
    setCountryPicker("");
    setPage(1);
    setHasSearched(false);
    setPreferenceNotice(null);
  }

  function toggleCountry(code: string) {
    if (!code) return;
    const normalized = code.toUpperCase();
    setFilters((current) => ({
      ...current,
      countries: current.countries.includes(normalized)
        ? current.countries.filter((item) => item !== normalized)
        : [...current.countries, normalized],
    }));
  }

  function toggleLanguage(value: string) {
    setFilters((current) => ({
      ...current,
      languages: current.languages.includes(value)
        ? current.languages.filter((item) => item !== value)
        : [...current.languages, value],
    }));
  }

  function toggleWorkplace(value: WorkplaceFilter) {
    setFilters((current) => ({
      ...current,
      workplaceTypes: current.workplaceTypes.includes(value)
        ? current.workplaceTypes.filter((item) => item !== value)
        : [...current.workplaceTypes, value],
    }));
  }

  function toggleCategory(value: string) {
    setFilters((current) => ({
      ...current,
      categories: current.categories.includes(value)
        ? current.categories.filter((item) => item !== value)
        : [...current.categories, value],
    }));
  }

  function savePreferences() {
    if (!userId) return;
    window.localStorage.setItem(
      preferenceStorageKey(userId),
      JSON.stringify(filters),
    );
    setPreferenceNotice("Search preferences saved locally.");
  }

  function updateFilters(patch: Partial<JobFiltersState>) {
    setFilters((current) => ({ ...current, ...patch }));
  }

  function toggleSaved(key: string) {
    setSavedJobs((current) => {
      const next = new Set(current);
      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  }

  function rememberResume(id: string, fileName: string) {
    setResumeId(id);
    setResumeFileName(fileName);
    if (userId) {
      window.localStorage.setItem(
        resumeStorageKey(userId),
        JSON.stringify({ resume_id: id, file_name: fileName }),
      );
    }
  }

  function forgetResume() {
    if (userId) {
      window.localStorage.removeItem(resumeStorageKey(userId));
    }
    setResumeId(null);
    setResumeFileName(null);
    setMatchReport(null);
    setMatchError(null);
  }

  async function runMatch(job: JobSummary, id: string) {
    setMatching(true);
    setMatchError(null);
    setMatchErrorIsAuth(false);
    setMatchReport(null);
    try {
      const detail = await fetchJob(job.job_id);
      const report = await matchResumeToJob(detail.job_id, id);
      setMatchReport(report);
    } catch (caught) {
      setMatchErrorIsAuth(caught instanceof ApiError && caught.status === 401);
      setMatchError(
        caught instanceof Error
          ? caught.message
          : "The CV match could not be completed.",
      );
    } finally {
      setMatching(false);
    }
  }

  function selectAndMatch(job: DisplayJob) {
    if (!job.jobId) return;
    const summary = jobs.find((candidate) => candidate.job_id === job.jobId);
    if (!summary) return;
    setSelectedJob(summary);
    setMatchReport(null);
    setMatchError(null);
    setMatchErrorIsAuth(false);
    if (resumeId) {
      void runMatch(summary, resumeId);
    }
    requestAnimationFrame(() => {
      panelRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
  }

  function openDetails(job: DisplayJob) {
    const requestId = detailRequestRef.current + 1;
    detailRequestRef.current = requestId;
    setDetailJob(job);
    setDetailData(null);
    setDetailError(null);

    if (job.jobId) {
      setDetailLoading(true);
      fetchJob(job.jobId)
        .then((detail) => {
          if (detailRequestRef.current === requestId) {
            setDetailData(detail);
          }
        })
        .catch((caught) => {
          if (detailRequestRef.current === requestId) {
            setDetailError(
              caught instanceof Error
                ? caught.message
                : "Job details could not be loaded.",
            );
          }
        })
        .finally(() => {
          if (detailRequestRef.current === requestId) {
            setDetailLoading(false);
          }
        });
    } else {
      setDetailLoading(false);
    }

    requestAnimationFrame(() => {
      detailRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
  }

  function closeDetails() {
    detailRequestRef.current += 1;
    setDetailJob(null);
    setDetailData(null);
    setDetailError(null);
    setDetailLoading(false);
  }

  async function uploadAndMatch(file: File) {
    if (!selectedJob) return;
    setUploading(true);
    setMatchError(null);
    setMatchErrorIsAuth(false);
    try {
      const uploaded = await uploadResume(file);
      rememberResume(uploaded.resume_id, uploaded.file_name);
      await runMatch(selectedJob, uploaded.resume_id);
    } catch (caught) {
      setMatchErrorIsAuth(caught instanceof ApiError && caught.status === 401);
      setMatchError(
        caught instanceof Error
          ? caught.message
          : "The CV could not be uploaded and matched.",
      );
    } finally {
      setUploading(false);
    }
  }

  const resultLabel = hasSearched ? "Matching active roles" : "Active roles";

  if (authLoading) {
    return (
      <div className="flex min-h-48 items-center justify-center rounded-[28px] bg-surface ring-1 ring-line/80">
        <div
          aria-hidden="true"
          className="h-8 w-8 animate-spin rounded-full border-2 border-line border-t-accent"
        />
      </div>
    );
  }

  if (session === null) {
    return (
      <div className="rounded-[28px] bg-surface p-8 text-center ring-1 ring-line/80 sm:p-10">
        <h2 className="ui-display text-2xl text-ink">
          Sign in to match your CV with jobs
        </h2>
        <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-muted">
          Live job listings and CV matches are private to your account. Sign in
          to search active roles and compare them with your CV.
        </p>
        <Link
          href="/login?redirect=/apps/job-discovery"
          className="ui-button ui-button-primary mt-5"
        >
          Sign in
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <form
        onSubmit={handleSearch}
        className="ui-surface p-4 sm:p-6"
        aria-label="Search jobs globally"
      >
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-end">
          <div>
            <label
              htmlFor="job-discovery-query"
              className="mb-2 block text-sm font-semibold text-ink"
            >
              Role, skills or keywords
            </label>
            <div className="relative">
              <SearchIcon className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
              <input
                id="job-discovery-query"
                type="search"
                value={filters.query}
                onChange={(event) =>
                  updateFilters({ query: event.target.value })
                }
                placeholder="e.g. React, data engineering, customer support"
                className="ui-field pl-10"
                autoComplete="off"
              />
            </div>
          </div>

          <button
            type="submit"
            disabled={jobsLoading}
            className="ui-button ui-button-primary w-full lg:w-auto"
          >
            {jobsLoading ? (
              <>
                <span
                  aria-hidden="true"
                  className="h-4 w-4 animate-spin rounded-full border-2 border-white/40 border-t-white"
                />
                Searching
              </>
            ) : (
              <>
                <SearchIcon />
                Search jobs
              </>
            )}
          </button>
        </div>

        <div className="mt-5 border-t border-line pt-5">
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted">
            Location
          </p>
          <div className="mt-3 grid gap-3 lg:grid-cols-3">
            <div>
              <label
                htmlFor="job-discovery-country"
                className="mb-2 block text-xs font-semibold text-ink"
              >
                Add a country
              </label>
              <CountrySelect
                id="job-discovery-country"
                value={countryPicker}
                onChange={(value) => {
                  if (value) toggleCountry(value);
                  setCountryPicker("");
                }}
                placeholder="Worldwide"
              />
            </div>
            <div>
              <label
                htmlFor="job-discovery-city"
                className="mb-2 block text-xs font-semibold text-ink"
              >
                City
              </label>
              <input
                id="job-discovery-city"
                value={filters.city}
                onChange={(event) =>
                  updateFilters({ city: event.target.value })
                }
                placeholder="e.g. Berlin"
                className="ui-field"
              />
            </div>
            <div>
              <label
                htmlFor="job-discovery-region"
                className="mb-2 block text-xs font-semibold text-ink"
              >
                Region / state
              </label>
              <input
                id="job-discovery-region"
                value={filters.region}
                onChange={(event) =>
                  updateFilters({ region: event.target.value })
                }
                placeholder="e.g. Bavaria"
                className="ui-field"
              />
            </div>
          </div>
          {filters.countries.length > 0 ? (
            <div className="mt-3 flex flex-wrap gap-2">
              {filters.countries.map((code) => (
                <button
                  key={code}
                  type="button"
                  onClick={() => toggleCountry(code)}
                  className="inline-flex items-center gap-1 rounded-full bg-accent-soft px-2.5 py-1 text-xs font-medium text-accent"
                  aria-label={`Remove ${countryNameFromCode(code)}`}
                >
                  {countryNameFromCode(code)} ×
                </button>
              ))}
            </div>
          ) : (
            <p className="mt-3 text-xs text-muted">
              Worldwide. Add one or more countries to narrow the search.
            </p>
          )}
        </div>

        <div className="mt-5 border-t border-line pt-5">
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted">
            Language
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            {LANGUAGE_OPTIONS.map((language) => {
              const selected = filters.languages.includes(language.value);
              return (
                <button
                  key={language.value}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => toggleLanguage(language.value)}
                  className={`rounded-full border px-2.5 py-1 text-xs font-medium transition-colors ${
                    selected
                      ? "border-accent bg-accent-soft text-accent"
                      : "border-line text-muted hover:border-ink-soft hover:text-ink"
                  }`}
                >
                  {language.label}
                </button>
              );
            })}
          </div>
          <div className="mt-3 max-w-xs">
            <label
              htmlFor="job-discovery-language-status"
              className="mb-2 block text-xs font-semibold text-ink"
            >
              Language requirement
            </label>
            <select
              id="job-discovery-language-status"
              value={filters.languageStatus}
              onChange={(event) =>
                updateFilters({
                  languageStatus: event.target.value as LanguageStatus,
                })
              }
              className="ui-field"
            >
              <option value="any">Any requirement status</option>
              <option value="mandatory">Mandatory only</option>
              <option value="preferred">Preferred only</option>
              <option value="optional">Optional only</option>
              <option value="unspecified">Unspecified only</option>
            </select>
          </div>
        </div>

        <div className="mt-5 border-t border-line pt-5">
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted">
            Workplace
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            {WORKPLACE_OPTIONS.map((option) => {
              const selected = filters.workplaceTypes.includes(option.value);
              return (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => toggleWorkplace(option.value)}
                  className={`rounded-full border px-2.5 py-1 text-xs font-medium transition-colors ${
                    selected
                      ? "border-accent bg-accent-soft text-accent"
                      : "border-line text-muted hover:border-ink-soft hover:text-ink"
                  }`}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
          <div className="mt-3 max-w-xs">
            <label
              htmlFor="job-discovery-remote-scope"
              className="mb-2 block text-xs font-semibold text-ink"
            >
              Remote scope
            </label>
            <select
              id="job-discovery-remote-scope"
              value={filters.remoteScope}
              onChange={(event) =>
                updateFilters({
                  remoteScope: event.target.value as RemoteScope | "",
                })
              }
              className="ui-field"
            >
              <option value="">Any remote scope</option>
              <option value="worldwide">Worldwide remote</option>
              <option value="location_restricted">
                Remote with location restrictions
              </option>
            </select>
          </div>
        </div>

        <details className="group mt-5 border-t border-line pt-5">
          <summary className="flex cursor-pointer items-center justify-between text-xs font-semibold uppercase tracking-[0.12em] text-muted marker:content-none">
            <span>
              Job categories
              {filters.categories.length > 0
                ? ` (${filters.categories.length} selected)`
                : ""}
            </span>
            <span
              aria-hidden="true"
              className="transition-transform group-open:rotate-180"
            >
              ▾
            </span>
          </summary>
          <div className="mt-3 grid max-h-56 gap-2 overflow-y-auto pr-1 sm:grid-cols-2 lg:grid-cols-3">
            {CATEGORY_OPTIONS.map((option) => {
              const selected = filters.categories.includes(option.value);
              return (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={selected}
                  onClick={() => toggleCategory(option.value)}
                  className={`rounded-lg border px-2.5 py-1.5 text-left text-xs font-medium transition-colors ${
                    selected
                      ? "border-accent bg-accent-soft text-accent"
                      : "border-line text-muted hover:border-ink-soft hover:text-ink"
                  }`}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
        </details>

        <div className="mt-5 grid gap-3 border-t border-line pt-5 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <label htmlFor="job-discovery-experience" className="mb-2 block text-xs font-semibold text-ink">
              Experience level
            </label>
            <select
              id="job-discovery-experience"
              value={filters.experienceLevel}
              onChange={(event) =>
                updateFilters({ experienceLevel: event.target.value })
              }
              className="ui-field"
            >
              <option value="">Any experience level</option>
              {EXPERIENCE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="job-discovery-employment" className="mb-2 block text-xs font-semibold text-ink">
              Employment type
            </label>
            <select
              id="job-discovery-employment"
              value={filters.employmentType}
              onChange={(event) =>
                updateFilters({ employmentType: event.target.value })
              }
              className="ui-field"
            >
              <option value="">Any employment type</option>
              <option value="Full-time">Full-time</option>
              <option value="Part-time">Part-time</option>
              <option value="Contract">Contract</option>
              <option value="Temporary">Temporary</option>
              <option value="Freelance">Freelance</option>
              <option value="Internship">Internship</option>
              <option value="Working student">Working student</option>
              <option value="Apprenticeship">Apprenticeship</option>
              <option value="Permanent">Permanent</option>
            </select>
          </div>
          <div>
            <label htmlFor="job-discovery-date" className="mb-2 block text-xs font-semibold text-ink">
              Date posted
            </label>
            <select
              id="job-discovery-date"
              value={filters.datePreset}
              onChange={(event) =>
                updateFilters({
                  datePreset: event.target.value as DatePreset,
                })
              }
              className="ui-field"
            >
              <option value="all">All available active jobs</option>
              <option value="24h">Last 24 hours</option>
              <option value="3d">Last 3 days</option>
              <option value="7d">Last 7 days</option>
              <option value="14d">Last 14 days</option>
              <option value="30d">Last 30 days</option>
              <option value="custom">Custom range</option>
            </select>
          </div>
          <div>
            <label htmlFor="job-discovery-sort" className="mb-2 block text-xs font-semibold text-ink">
              Sort
            </label>
            <select
              id="job-discovery-sort"
              value={filters.sort}
              onChange={(event) =>
                updateFilters({
                  sort: event.target.value as "newest" | "posted",
                })
              }
              className="ui-field"
            >
              <option value="posted">Newest first</option>
              <option value="newest">Recently discovered</option>
            </select>
          </div>
          {filters.datePreset === "custom" ? (
            <>
              <div>
                <label htmlFor="job-discovery-date-from" className="mb-2 block text-xs font-semibold text-ink">
                  Posted from
                </label>
                <input
                  id="job-discovery-date-from"
                  type="date"
                  value={filters.customFrom}
                  onChange={(event) =>
                    updateFilters({ customFrom: event.target.value })
                  }
                  className="ui-field"
                />
              </div>
              <div>
                <label htmlFor="job-discovery-date-to" className="mb-2 block text-xs font-semibold text-ink">
                  Posted to
                </label>
                <input
                  id="job-discovery-date-to"
                  type="date"
                  value={filters.customTo}
                  onChange={(event) =>
                    updateFilters({ customTo: event.target.value })
                  }
                  className="ui-field"
                />
              </div>
            </>
          ) : null}
        </div>

        <div className="mt-5 border-t border-line pt-5">
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted">
            Additional filters
          </p>
          <div className="mt-3 flex flex-wrap gap-4 text-xs text-ink-soft">
            <label className="inline-flex items-center gap-2">
              <input
                type="checkbox"
                checked={filters.hasSalary}
                onChange={(event) =>
                  updateFilters({ hasSalary: event.target.checked })
                }
              />
              Salary disclosed
            </label>
            <label className="inline-flex items-center gap-2">
              <input
                type="checkbox"
                checked={filters.visaSponsorship}
                onChange={(event) =>
                  updateFilters({ visaSponsorship: event.target.checked })
                }
              />
              Visa sponsorship disclosed
            </label>
            <label className="inline-flex items-center gap-2">
              <input
                type="checkbox"
                checked={filters.relocationAssistance}
                onChange={(event) =>
                  updateFilters({ relocationAssistance: event.target.checked })
                }
              />
              Relocation assistance disclosed
            </label>
          </div>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <input
              value={filters.educationRequirement}
              onChange={(event) =>
                updateFilters({ educationRequirement: event.target.value })
              }
              placeholder="Education requirement, e.g. Bachelor"
              className="ui-field"
            />
            <input
              value={filters.experienceRequirement}
              onChange={(event) =>
                updateFilters({ experienceRequirement: event.target.value })
              }
              placeholder="Experience requirement, e.g. 3+ years"
              className="ui-field"
            />
          </div>
        </div>

        <div className="mt-5 flex flex-wrap items-center gap-3">
          <button type="submit" disabled={jobsLoading} className="ui-button ui-button-primary">
            {jobsLoading ? "Searching…" : "Search jobs"}
          </button>
          <button
            type="button"
            onClick={savePreferences}
            className="ui-button ui-button-secondary"
          >
            Save search preferences
          </button>
          <button
            type="button"
            onClick={resetSearch}
            className="ui-button ui-button-secondary"
          >
            Clear filters
          </button>
          {preferenceNotice ? (
            <span className="text-xs text-muted">{preferenceNotice}</span>
          ) : null}
        </div>

        <p className="mt-3 text-xs leading-5 text-muted">
          Search worldwide by default. Country, language, category, date,
          experience, workplace and employment filters combine server-side.
          Remote roles can be combined with a country or region for
          geographically restricted remote work.
        </p>
      </form>

      {selectedJob && (
        <div ref={panelRef}>
          <JobMatchPanel
            job={selectedJob}
            resumeId={resumeId}
            resumeFileName={resumeFileName}
            uploading={uploading}
            matching={matching}
            report={matchReport}
            error={matchError}
            errorIsAuth={matchErrorIsAuth}
            onClose={() => {
              setSelectedJob(null);
              setMatchReport(null);
              setMatchError(null);
            }}
            onMatch={() => {
              if (resumeId) void runMatch(selectedJob, resumeId);
            }}
            onUpload={(file) => void uploadAndMatch(file)}
            onForgetResume={forgetResume}
          />
        </div>
      )}

      {detailJob && (
        <div ref={detailRef}>
          <JobDetailPanel
            title={detailJob.title}
            company={detailJob.company}
            location={detailJob.location}
            employmentType={detailJob.employmentType}
            summaryDescription={detailJob.description}
            language={detailData?.language ?? detailJob.language}
            loading={detailLoading}
            detail={detailData}
            error={detailError}
            onClose={closeDetails}
            onMatch={
              detailJob.jobId ? () => selectAndMatch(detailJob) : null
            }
          />
        </div>
      )}

      <section aria-labelledby="job-results-heading" aria-busy={jobsLoading}>
        <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2
              id="job-results-heading"
              className="ui-display text-2xl text-ink sm:text-3xl"
            >
              {resultLabel}
            </h2>
            <p className="mt-1 text-sm text-muted" aria-live="polite">
              {jobsLoading
                ? "Finding roles..."
                : `${displayJobs.length} ${
                    displayJobs.length === 1 ? "role" : "roles"
                  } shown${
                    activeFilters.query
                      ? ` for “${activeFilters.query}”`
                      : ""
                  }.`}
            </p>
          </div>
          <p className="text-xs font-medium text-muted">
            {savedJobs.size} saved in this session
          </p>
        </div>

        {viewState.status === "loading" ? (
          <div className="grid gap-4 lg:grid-cols-2">
            <LoadingCard />
            <LoadingCard />
            <LoadingCard />
            <LoadingCard />
          </div>
        ) : viewState.status === "error" ? (
          <div
            role="alert"
            className="rounded-[28px] border border-dashed border-danger/40 bg-surface/60 p-10 text-center"
          >
            <h3 className="ui-display text-2xl text-ink">
              Job opportunities could not be loaded
            </h3>
            <p className="mx-auto mt-2 max-w-md text-sm leading-6 text-muted">
              {viewState.message}
            </p>
            <button
              type="button"
              onClick={() => setJobsReloadToken((token) => token + 1)}
              className="ui-button ui-button-secondary mt-6"
            >
              Retry
            </button>
          </div>
        ) : viewState.status === "empty" ? (
          <div className="rounded-[28px] border border-dashed border-line bg-surface/60 p-10 text-center">
            <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-accent-soft text-accent">
              <SearchIcon className="h-5 w-5" />
            </span>
            <p className="mx-auto mt-5 max-w-md text-sm leading-6 text-muted">
              {viewState.message}
            </p>
            {(hasSearched || filtersActive) && (
              <button
                type="button"
                onClick={resetSearch}
                className="ui-button ui-button-secondary mt-6"
              >
                Clear filters
              </button>
            )}
          </div>
        ) : (
          <ul className="grid list-none gap-4 lg:grid-cols-2">
            {viewState.jobs.map((job) => (
              <li key={job.key} className="flex">
                <JobCard
                  job={job}
                  saved={savedJobs.has(job.key)}
                  onToggleSave={toggleSaved}
                  onMatch={() => selectAndMatch(job)}
                  onViewDetails={() => openDetails(job)}
                  matching={
                    (matching || uploading) &&
                    selectedJob?.job_id === job.jobId
                  }
                />
              </li>
            ))}
          </ul>
        )}

        {viewState.status === "ready" && totalPages > 1 ? (
          <div className="mt-5 flex items-center justify-between gap-3">
            <button
              type="button"
              onClick={() => setPage((current) => Math.max(1, current - 1))}
              disabled={page <= 1 || jobsLoading}
              className="ui-button ui-button-secondary"
            >
              Previous
            </button>
            <p className="text-xs font-medium text-muted">
              Page {page} of {totalPages}
            </p>
            <button
              type="button"
              onClick={() =>
                setPage((current) => Math.min(totalPages, current + 1))
              }
              disabled={page >= totalPages || jobsLoading}
              className="ui-button ui-button-secondary"
            >
              Next
            </button>
          </div>
        ) : null}
      </section>
    </div>
  );
}
