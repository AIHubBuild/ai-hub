import { API_URL, ApiError, errorMessage } from "./api";
import { authHeaders } from "./supabase";

export interface AdminCompany {
  company_id: string;
  name: string;
  website: string | null;
  normalized_domain: string | null;
  industry: string | null;
  headquarters: string | null;
  country_code: string | null;
  is_active: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface AdminSource {
  source_id: string;
  company_id: string;
  source_type: string;
  provider: string;
  identifier: string;
  region: string;
  base_url: string | null;
  display_name: string | null;
  status: string;
  terms_reviewed: boolean;
  robots_reviewed: boolean;
  terms_reference: string | null;
  access_restrictions: string | null;
  config: Record<string, unknown> | null;
  approved_by_admin_id: string | null;
  approved_at: string | null;
  last_scanned_at: string | null;
  last_scan_status: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ScanSourceResult {
  scan_source_id: string;
  career_source_id: string | null;
  company_id: string | null;
  company_name: string | null;
  provider: string;
  identifier: string;
  region: string;
  status: string;
  http_status: number | null;
  postings_fetched: number;
  postings_created: number;
  postings_updated: number;
  postings_unchanged: number;
  duplicates_detected: number;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface AdminScanSummary {
  scan_id: string;
  initiated_by_user_id: string | null;
  trigger: string;
  status: string;
  terminal_reason: string;
  scope_company_id: string | null;
  scope_career_source_id: string | null;
  started_at: string | null;
  finished_at: string | null;
  sources_total: number;
  sources_succeeded: number;
  sources_failed: number;
  postings_seen: number;
  postings_created: number;
  postings_updated: number;
  postings_unchanged: number;
  duplicates_detected: number;
  error_summary: string | null;
  created_at: string | null;
}

export interface AdminScanDetail extends AdminScanSummary {
  sources: ScanSourceResult[];
}

interface PageData<T> {
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
  items: T[];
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

export async function fetchCompanies(): Promise<AdminCompany[]> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/companies?page=1&page_size=100`,
    { headers: await authHeaders(), cache: "no-store" },
  );
  const body = await requireOk<Envelope<PageData<AdminCompany>>>(response);
  return body.data.items;
}

export async function createCompany(payload: {
  name: string;
  website?: string;
  industry?: string;
  headquarters?: string;
  country_code?: string;
}): Promise<AdminCompany> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/companies`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(await authHeaders()),
      },
      body: JSON.stringify(payload),
    },
  );
  const body = await requireOk<Envelope<AdminCompany>>(response);
  return body.data;
}

export async function fetchSources(): Promise<AdminSource[]> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/sources?page=1&page_size=100`,
    { headers: await authHeaders(), cache: "no-store" },
  );
  const body = await requireOk<Envelope<PageData<AdminSource>>>(response);
  return body.data.items;
}

export async function createSource(
  companyId: string,
  payload: {
    provider: "greenhouse" | "lever";
    identifier: string;
    region?: string;
    display_name?: string;
    terms_reference: string;
    access_restrictions?: string;
    verification_evidence?: string;
  },
): Promise<AdminSource> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/companies/${companyId}/sources`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(await authHeaders()),
      },
      body: JSON.stringify({
        source_type: "ats_api",
        provider: payload.provider,
        identifier: payload.identifier,
        region: payload.region?.trim() || "global",
        display_name: payload.display_name?.trim() || null,
        terms_reviewed: true,
        terms_reference: payload.terms_reference.trim(),
        access_restrictions:
          payload.access_restrictions?.trim() || null,
        config: payload.verification_evidence?.trim()
          ? { verification_evidence: payload.verification_evidence.trim() }
          : null,
      }),
    },
  );
  const body = await requireOk<Envelope<AdminSource>>(response);
  return body.data;
}

export async function approveSource(
  sourceId: string,
  reviewNotes?: string,
): Promise<AdminSource> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/sources/${sourceId}/approve`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(await authHeaders()),
      },
      body: JSON.stringify({
        review_notes: reviewNotes?.trim() || null,
      }),
    },
  );
  const body = await requireOk<Envelope<AdminSource>>(response);
  return body.data;
}

export async function disableSource(
  sourceId: string,
  reason: string,
): Promise<AdminSource> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/sources/${sourceId}/disable`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(await authHeaders()),
      },
      body: JSON.stringify({ reason: reason.trim() }),
    },
  );
  const body = await requireOk<Envelope<AdminSource>>(response);
  return body.data;
}

export async function triggerScan(scope: {
  career_source_id?: string;
  company_id?: string;
}): Promise<AdminScanDetail> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/scans`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(await authHeaders()),
      },
      body: JSON.stringify(scope),
    },
  );
  const body = await requireOk<Envelope<AdminScanDetail>>(response);
  return body.data;
}

export async function fetchScans(): Promise<AdminScanSummary[]> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/scans?page=1&page_size=25`,
    { headers: await authHeaders(), cache: "no-store" },
  );
  const body = await requireOk<Envelope<PageData<AdminScanSummary>>>(response);
  return body.data.items;
}

export async function fetchScan(scanId: string): Promise<AdminScanDetail> {
  const response = await fetch(
    `${API_URL}/api/v1/job-discovery/scans/${scanId}`,
    { headers: await authHeaders(), cache: "no-store" },
  );
  const body = await requireOk<Envelope<AdminScanDetail>>(response);
  return body.data;
}
