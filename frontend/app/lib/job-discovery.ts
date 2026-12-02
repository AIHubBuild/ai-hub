import { API_URL, ApiError, errorMessage } from "./api";
import { authHeaders } from "./supabase";
import {
  buildJobSearchParams,
  type JobSearchParams,
} from "./job-search-params";

export type LanguageFilter = "english" | "german" | "english_or_german";
export type WorkplaceFilter = "onsite" | "hybrid" | "remote" | "unknown";
export type RemoteScope = "worldwide" | "location_restricted";
export type LanguageStatus =
  | "any"
  | "mandatory"
  | "preferred"
  | "optional"
  | "unspecified";

export interface JobLanguage {
  working_language: string;
  mandatory: string[];
  preferred: string[];
  optional: string[];
  requirements_specified: boolean;
}

export interface JobSummary {
  job_id: string;
  company_id: string;
  company_name: string | null;
  provider: string;
  title: string;
  description_snippet: string;
  location_text: string | null;
  city: string | null;
  region: string | null;
  country_code: string | null;
  workplace_type: string;
  employment_type: string | null;
  department: string | null;
  salary_text: string | null;
  posted_at: string | null;
  provider_updated_at: string | null;
  expires_at: string | null;
  source_url: string;
  apply_url: string;
  status: string;
  language: JobLanguage;
  category: string;
  category_label: string;
  category_group: string;
  category_group_label: string;
  experience_level: string;
  experience_level_label: string;
  visa_sponsorship: boolean | null;
  relocation_assistance: boolean | null;
  education_requirement: string | null;
  experience_requirement: string | null;
  experience_min_years: number | null;
  salary_disclosed: boolean;
  skills: string[];
  first_seen_at: string | null;
  last_seen_at: string | null;
}

export interface JobDetail extends JobSummary {
  description: string;
  description_truncated: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface JobListData {
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
  items: JobSummary[];
}

export interface MatchRequirementEvidence {
  term: string;
  status: string;
  category: string;
  evidence: string[];
  section?: string | null;
  detail?: string;
  mandatory?: boolean;
}

export interface MatchScoreBreakdown {
  category: string;
  weight: number;
  total: number;
  supported: number;
  partial: number;
  unverified?: number;
  missing: number;
  score: number;
}

export interface JobMatchReport {
  job: {
    job_id: string;
    title: string;
    company_name: string | null;
    status: string;
  };
  resume_id: string;
  run_id: string;
  match_score: number;
  score_label: string;
  requirement_coverage: number | null;
  evidence_confidence: number | null;
  matching_keywords: string[];
  partial_keywords: string[];
  unverified_keywords: string[];
  missing_keywords: string[];
  requirement_analysis: MatchRequirementEvidence[];
  score_breakdown: MatchScoreBreakdown[];
  job_description_warning: string | null;
  recommendations: string | null;
}

async function fetchWithTimeout(
  input: string,
  init: RequestInit,
  timeoutMs = 20000,
): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(input, { ...init, signal: controller.signal });
  } finally {
    window.clearTimeout(timer);
  }
}

interface Envelope<T> {
  success: boolean;
  message: string;
  data: T;
}

async function requireOk<T>(response: Response): Promise<T> {
  if (!response.ok) {
    throw new ApiError(await errorMessage(response), response.status);
  }
  return (await response.json()) as T;
}

export async function fetchJobs(
  search: JobSearchParams = {},
): Promise<JobListData> {
  const params = buildJobSearchParams(search);
  const response = await fetchWithTimeout(
    `${API_URL}/api/v1/job-discovery/jobs?${params.toString()}`,
    { headers: await authHeaders(), cache: "no-store" },
  );
  const body = await requireOk<Envelope<JobListData>>(response);
  return body.data;
}

export async function fetchJob(jobId: string): Promise<JobDetail> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/jobs/${jobId}`,
    { headers: await authHeaders(), cache: "no-store" },
  );
  const body = await requireOk<Envelope<JobDetail>>(response);
  return body.data;
}

export async function matchResumeToJob(
  jobId: string,
  resumeId: string,
  styleNotes?: string,
): Promise<JobMatchReport> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/jobs/${jobId}/match`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(await authHeaders()),
      },
      body: JSON.stringify({
        resume_id: resumeId,
        style_notes: styleNotes?.trim() || null,
      }),
    },
  );
  const body = await requireOk<Envelope<JobMatchReport>>(response);
  return body.data;
}
