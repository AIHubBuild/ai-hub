"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError } from "../../lib/api";
import {
  approveSource,
  createCompany,
  createSource,
  disableSource,
  fetchCompanies,
  fetchScan,
  fetchScans,
  fetchSources,
  triggerScan,
  type AdminCompany,
  type AdminScanDetail,
  type AdminScanSummary,
  type AdminSource,
} from "../../lib/job-discovery-admin";
import { normalizeScanSources, scanDetailState } from "./scan-detail";
import {
  AdminErrorState,
  AdminPageHeader,
  EmptyState,
  LoadingPanel,
  Panel,
  formatDateTime,
} from "../components/admin-ui";

type BusyAction = string | null;

function statusClass(status: string): string {
  if (status === "approved" || status === "success" || status === "completed") {
    return "border-success/25 text-success";
  }
  if (
    status === "pending" ||
    status === "running" ||
    status === "completed_with_errors"
  ) {
    return "border-amber-500/30 text-amber-700";
  }
  return "border-danger/25 text-danger";
}

function StatusBadge({ status }: { status: string }) {
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-1 text-[11px] font-medium ${statusClass(status)}`}
    >
      {status}
    </span>
  );
}

function errorText(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : error instanceof Error
      ? error.message
      : "The request failed.";
}

export function JobDiscoveryAdmin() {
  const [companies, setCompanies] = useState<AdminCompany[]>([]);
  const [sources, setSources] = useState<AdminSource[]>([]);
  const [scans, setScans] = useState<AdminScanSummary[]>([]);
  const [selectedScan, setSelectedScan] = useState<AdminScanDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [lastScanId, setLastScanId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<BusyAction>(null);

  const [companyForm, setCompanyForm] = useState({
    name: "",
    website: "",
    industry: "",
    headquarters: "",
    country_code: "DE",
  });
  const [sourceForm, setSourceForm] = useState({
    company_id: "",
    provider: "greenhouse" as "greenhouse" | "lever",
    identifier: "",
    region: "global",
    display_name: "",
    terms_reference: "https://www.greenhouse.com/privacy-policy",
    access_restrictions:
      "Public provider job board API; no authentication; no crawling.",
    verification_evidence: "",
  });

  const companyNames = useMemo(
    () =>
      new Map(
        companies.map((company) => [company.company_id, company.name]),
      ),
    [companies],
  );

  const approvedSources = useMemo(
    () => sources.filter((source) => source.status === "approved"),
    [sources],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextCompanies, nextSources, nextScans] = await Promise.all([
        fetchCompanies(),
        fetchSources(),
        fetchScans(),
      ]);
      setCompanies(nextCompanies);
      setSources(nextSources);
      setScans(nextScans);
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const run = async () => {
      await Promise.resolve();
      if (!active) return;
      await load();
    };
    void run();
    return () => {
      active = false;
    };
  }, [load]);

  async function handleCreateCompany(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy("company");
    setError(null);
    setNotice(null);
    try {
      const company = await createCompany({
        name: companyForm.name.trim(),
        website: companyForm.website.trim() || undefined,
        industry: companyForm.industry.trim() || undefined,
        headquarters: companyForm.headquarters.trim() || undefined,
        country_code: companyForm.country_code.trim() || undefined,
      });
      setCompanyForm({
        name: "",
        website: "",
        industry: "",
        headquarters: "",
        country_code: "DE",
      });
      setNotice(`Company created: ${company.name}`);
      await load();
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setBusy(null);
    }
  }

  async function handleCreateSource(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy("source");
    setError(null);
    setNotice(null);
    try {
      const source = await createSource(sourceForm.company_id, {
        provider: sourceForm.provider,
        identifier: sourceForm.identifier,
        region: sourceForm.region,
        display_name: sourceForm.display_name,
        terms_reference: sourceForm.terms_reference,
        access_restrictions: sourceForm.access_restrictions,
        verification_evidence: sourceForm.verification_evidence,
      });
      setNotice(
        `Source created as pending: ${source.provider}/${source.identifier}`,
      );
      setSourceForm((current) => ({
        ...current,
        identifier: "",
        display_name: "",
        verification_evidence: "",
      }));
      await load();
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setBusy(null);
    }
  }

  async function handleApprove(source: AdminSource) {
    setBusy(`approve:${source.source_id}`);
    setError(null);
    setNotice(null);
    try {
      await approveSource(
        source.source_id,
        "Verified public provider board and reviewed access conditions.",
      );
      setNotice(`Source approved: ${source.provider}/${source.identifier}`);
      await load();
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setBusy(null);
    }
  }

  async function handleDisable(source: AdminSource) {
    const reason = window.prompt(
      `Reason for disabling ${source.provider}/${source.identifier}:`,
    );
    if (!reason || reason.trim().length < 3) {
      return;
    }
    setBusy(`disable:${source.source_id}`);
    setError(null);
    setNotice(null);
    try {
      await disableSource(source.source_id, reason.trim());
      setNotice(`Source disabled: ${source.provider}/${source.identifier}`);
      await load();
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setBusy(null);
    }
  }

  async function handleScan(scope: {
    career_source_id?: string;
    company_id?: string;
  }, label: string) {
    setBusy(`scan:${label}`);
    setError(null);
    setNotice(null);
    try {
      const scan = await triggerScan(scope);
      setNotice(
        `Scan completed: created ${scan.postings_created}, updated ${scan.postings_updated}, unchanged ${scan.postings_unchanged}.`,
      );
      setSelectedScan(scan);
      setLastScanId(scan.scan_id);
      setDetailError(null);
      await load();
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setBusy(null);
    }
  }

  async function handleViewScan(scanId: string) {
    setBusy(`view:${scanId}`);
    setDetailLoading(true);
    setDetailError(null);
    setLastScanId(scanId);
    setSelectedScan(null);
    try {
      setSelectedScan(await fetchScan(scanId));
    } catch (caught) {
      setDetailError(errorText(caught));
    } finally {
      setDetailLoading(false);
      setBusy(null);
    }
  }

  const scanSources = selectedScan
    ? normalizeScanSources(selectedScan.sources)
    : [];
  const detailState = scanDetailState({
    selectedScan,
    loading: detailLoading,
    error: detailError,
  });

  if (loading) {
    return <LoadingPanel label="Loading companies, sources and scans…" />;
  }

  if (error && companies.length === 0 && sources.length === 0) {
    return (
      <AdminErrorState
        title="Job Discovery administration could not be loaded"
        message={error}
        onRetry={() => void load()}
      />
    );
  }

  return (
    <div className="space-y-6">
      <AdminPageHeader
        eyebrow="Job Discovery"
        title="Sources and scans"
        description="Register verified employers and provider boards, approve sources, run bounded manual scans, and inspect genuine ingestion results."
      />

      {error ? (
        <div
          role="alert"
          className="rounded-2xl border border-danger/30 bg-surface p-4 text-sm text-ink-soft"
        >
          {error}
        </div>
      ) : null}
      {notice ? (
        <div className="rounded-2xl border border-success/25 bg-surface p-4 text-sm text-ink-soft">
          {notice}
        </div>
      ) : null}

      <Panel
        title="Companies"
        description="Register the employer’s official website and normalized domain."
      >
        <form onSubmit={handleCreateCompany} className="grid gap-3 sm:grid-cols-2">
          <input
            required
            placeholder="Company name"
            value={companyForm.name}
            onChange={(event) =>
              setCompanyForm({ ...companyForm, name: event.target.value })
            }
            className="ui-field"
          />
          <input
            placeholder="Official website, e.g. https://example.com"
            value={companyForm.website}
            onChange={(event) =>
              setCompanyForm({ ...companyForm, website: event.target.value })
            }
            className="ui-field"
          />
          <input
            placeholder="Industry"
            value={companyForm.industry}
            onChange={(event) =>
              setCompanyForm({ ...companyForm, industry: event.target.value })
            }
            className="ui-field"
          />
          <input
            placeholder="Headquarters"
            value={companyForm.headquarters}
            onChange={(event) =>
              setCompanyForm({
                ...companyForm,
                headquarters: event.target.value,
              })
            }
            className="ui-field"
          />
          <input
            placeholder="Country code, e.g. DE"
            maxLength={2}
            value={companyForm.country_code}
            onChange={(event) =>
              setCompanyForm({
                ...companyForm,
                country_code: event.target.value.toUpperCase(),
              })
            }
            className="ui-field"
          />
          <button
            type="submit"
            disabled={busy === "company"}
            className="ui-button ui-button-primary"
          >
            {busy === "company" ? "Creating…" : "Create company"}
          </button>
        </form>

        <div className="mt-5 overflow-x-auto">
          {companies.length === 0 ? (
            <EmptyState
              title="No companies registered"
              message="Add a genuine employer before registering a provider source."
            />
          ) : (
            <table className="w-full min-w-[40rem] text-left text-sm">
              <thead className="border-b border-line text-xs uppercase tracking-wide text-muted">
                <tr>
                  <th className="py-2 pr-4">Company</th>
                  <th className="py-2 pr-4">Website</th>
                  <th className="py-2 pr-4">Country</th>
                  <th className="py-2">Status</th>
                </tr>
              </thead>
              <tbody>
                {companies.map((company) => (
                  <tr key={company.company_id} className="border-b border-line/70">
                    <td className="py-3 pr-4 font-medium text-ink">
                      {company.name}
                    </td>
                    <td className="py-3 pr-4 text-muted">
                      {company.normalized_domain ?? company.website ?? "—"}
                    </td>
                    <td className="py-3 pr-4 text-muted">
                      {company.country_code ?? "—"}
                    </td>
                    <td className="py-3">
                      <StatusBadge
                        status={company.is_active ? "active" : "inactive"}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </Panel>

      <Panel
        title="Provider sources"
        description="Create a pending Greenhouse or Lever source, then approve it after verifying the public board."
        action={
          <button
            type="button"
            disabled={approvedSources.length === 0 || busy !== null}
            onClick={() => void handleScan({}, "all")}
            className="ui-button ui-button-primary px-3 py-1.5 text-xs"
          >
            {busy === "scan:all" ? "Scanning…" : "Scan all approved"}
          </button>
        }
      >
        <form onSubmit={handleCreateSource} className="grid gap-3 sm:grid-cols-2">
          <select
            required
            value={sourceForm.company_id}
            onChange={(event) =>
              setSourceForm({ ...sourceForm, company_id: event.target.value })
            }
            className="ui-field"
          >
            <option value="">Select company</option>
            {companies.map((company) => (
              <option key={company.company_id} value={company.company_id}>
                {company.name}
              </option>
            ))}
          </select>
          <select
            value={sourceForm.provider}
            onChange={(event) => {
              const provider = event.target.value as "greenhouse" | "lever";
              setSourceForm({
                ...sourceForm,
                provider,
                terms_reference:
                  provider === "lever"
                    ? "https://www.lever.co/terms"
                    : "https://www.greenhouse.com/privacy-policy",
              });
            }}
            className="ui-field"
          >
            <option value="greenhouse">Greenhouse</option>
            <option value="lever">Lever</option>
          </select>
          <input
            required
            placeholder="Verified provider identifier"
            value={sourceForm.identifier}
            onChange={(event) =>
              setSourceForm({ ...sourceForm, identifier: event.target.value })
            }
            className="ui-field"
          />
          <input
            placeholder="Region, e.g. global or eu"
            value={sourceForm.region}
            onChange={(event) =>
              setSourceForm({ ...sourceForm, region: event.target.value })
            }
            className="ui-field"
          />
          <input
            placeholder="Display name"
            value={sourceForm.display_name}
            onChange={(event) =>
              setSourceForm({
                ...sourceForm,
                display_name: event.target.value,
              })
            }
            className="ui-field"
          />
          <input
            required
            placeholder="Reviewed terms/reference URL"
            value={sourceForm.terms_reference}
            onChange={(event) =>
              setSourceForm({
                ...sourceForm,
                terms_reference: event.target.value,
              })
            }
            className="ui-field"
          />
          <textarea
            rows={3}
            placeholder="Verification evidence: official careers page, provider board URL, API check and date."
            value={sourceForm.verification_evidence}
            onChange={(event) =>
              setSourceForm({
                ...sourceForm,
                verification_evidence: event.target.value,
              })
            }
            className="ui-field resize-none sm:col-span-2"
          />
          <button
            type="submit"
            disabled={busy === "source" || companies.length === 0}
            className="ui-button ui-button-primary sm:col-span-2"
          >
            {busy === "source" ? "Creating…" : "Create pending source"}
          </button>
        </form>

        <div className="mt-5 overflow-x-auto">
          {sources.length === 0 ? (
            <EmptyState
              title="No provider sources"
              message="Register a verified Greenhouse or Lever board for an employer."
            />
          ) : (
            <table className="w-full min-w-[58rem] text-left text-sm">
              <thead className="border-b border-line text-xs uppercase tracking-wide text-muted">
                <tr>
                  <th className="py-2 pr-4">Company</th>
                  <th className="py-2 pr-4">Provider</th>
                  <th className="py-2 pr-4">Identifier</th>
                  <th className="py-2 pr-4">Status</th>
                  <th className="py-2 pr-4">Last scan</th>
                  <th className="py-2">Actions</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((source) => (
                  <tr key={source.source_id} className="border-b border-line/70">
                    <td className="py-3 pr-4 font-medium text-ink">
                      {companyNames.get(source.company_id) ?? source.company_id}
                    </td>
                    <td className="py-3 pr-4 text-muted">{source.provider}</td>
                    <td className="py-3 pr-4 font-mono text-xs text-muted">
                      {source.identifier}
                    </td>
                    <td className="py-3 pr-4">
                      <StatusBadge status={source.status} />
                    </td>
                    <td className="py-3 pr-4 text-xs text-muted">
                      {formatDateTime(source.last_scanned_at)}
                      {source.last_scan_status
                        ? ` · ${source.last_scan_status}`
                        : ""}
                    </td>
                    <td className="py-3">
                      <div className="flex flex-wrap gap-2">
                        {source.status === "pending" ? (
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() => void handleApprove(source)}
                            className="ui-button ui-button-secondary px-2.5 py-1 text-xs"
                          >
                            Approve
                          </button>
                        ) : null}
                        {source.status === "approved" ? (
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() =>
                              void handleScan(
                                { career_source_id: source.source_id },
                                source.source_id,
                              )
                            }
                            className="ui-button ui-button-primary px-2.5 py-1 text-xs"
                          >
                            Scan
                          </button>
                        ) : null}
                        {source.status !== "disabled" ? (
                          <button
                            type="button"
                            disabled={busy !== null}
                            onClick={() => void handleDisable(source)}
                            className="ui-button ui-button-secondary px-2.5 py-1 text-xs"
                          >
                            Disable
                          </button>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </Panel>

      <Panel
        title="Manual scans"
        description="Scan results are recorded by the backend; source errors are shown without provider credentials."
      >
        {scans.length === 0 ? (
          <EmptyState
            title="No scans yet"
            message="Approve at least one source and run a manual scan."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[48rem] text-left text-sm">
              <thead className="border-b border-line text-xs uppercase tracking-wide text-muted">
                <tr>
                  <th className="py-2 pr-4">Started</th>
                  <th className="py-2 pr-4">Status</th>
                  <th className="py-2 pr-4">Created</th>
                  <th className="py-2 pr-4">Updated</th>
                  <th className="py-2 pr-4">Unchanged</th>
                  <th className="py-2">Details</th>
                </tr>
              </thead>
              <tbody>
                {scans.map((scan) => (
                  <tr key={scan.scan_id} className="border-b border-line/70">
                    <td className="py-3 pr-4 text-muted">
                      {formatDateTime(scan.started_at)}
                    </td>
                    <td className="py-3 pr-4">
                      <StatusBadge status={scan.status} />
                    </td>
                    <td className="py-3 pr-4">{scan.postings_created}</td>
                    <td className="py-3 pr-4">{scan.postings_updated}</td>
                    <td className="py-3 pr-4">{scan.postings_unchanged}</td>
                    <td className="py-3">
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => void handleViewScan(scan.scan_id)}
                        className="ui-button ui-button-secondary px-2.5 py-1 text-xs"
                      >
                        View
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {detailState === "loading" ? (
          <div className="mt-6">
            <LoadingPanel label="Loading scan details…" />
          </div>
        ) : detailState === "error" ? (
          <div className="mt-6">
            <AdminErrorState
              title="Scan details could not be loaded"
              message={detailError ?? "The request failed."}
              onRetry={
                lastScanId
                  ? () => void handleViewScan(lastScanId)
                  : undefined
              }
            />
          </div>
        ) : detailState === "none" || selectedScan === null ? (
          <div className="mt-6">
            <EmptyState
              title="No scan selected"
              message="Select a scan from the history above to view source-level results."
            />
          </div>
        ) : (
          <div className="mt-6 rounded-xl border border-line p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-sm font-semibold text-ink">
                  Scan {selectedScan.scan_id.slice(0, 8)}
                </p>
                <p className="mt-1 text-xs text-muted">
                  {selectedScan.terminal_reason} ·{" "}
                  {formatDateTime(selectedScan.started_at)}
                </p>
              </div>
              <StatusBadge status={selectedScan.status} />
            </div>
            {selectedScan.error_summary ? (
              <p className="mt-3 border-l-2 border-danger bg-surface-muted px-3 py-2 text-xs text-ink-soft">
                {selectedScan.error_summary}
              </p>
            ) : null}
            {scanSources.length === 0 ? (
              <p className="mt-4 text-sm text-muted">
                No source-level results were recorded for this scan.
              </p>
            ) : (
              <div className="mt-4 overflow-x-auto">
                <table className="w-full min-w-[52rem] text-left text-xs">
                  <thead className="border-b border-line uppercase tracking-wide text-muted">
                    <tr>
                      <th className="py-2 pr-3">Source</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 pr-3">Fetched</th>
                      <th className="py-2 pr-3">Created</th>
                      <th className="py-2 pr-3">Updated</th>
                      <th className="py-2 pr-3">Unchanged</th>
                      <th className="py-2">Error</th>
                    </tr>
                  </thead>
                  <tbody>
                    {scanSources.map((source) => (
                      <tr
                        key={source.scan_source_id}
                        className="border-b border-line/70"
                      >
                        <td className="py-2 pr-3 text-ink">
                          {source.company_name ?? source.identifier} ·{" "}
                          {source.provider}
                        </td>
                        <td className="py-2 pr-3">
                          <StatusBadge status={source.status} />
                        </td>
                        <td className="py-2 pr-3">{source.postings_fetched}</td>
                        <td className="py-2 pr-3">{source.postings_created}</td>
                        <td className="py-2 pr-3">{source.postings_updated}</td>
                        <td className="py-2 pr-3">
                          {source.postings_unchanged}
                        </td>
                        <td className="py-2 text-muted">
                          {source.error_code
                            ? `${source.error_code}: ${source.error_message ?? ""}`
                            : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </Panel>
    </div>
  );
}
