import type {
  AdminScanDetail,
  ScanSourceResult,
} from "../../lib/job-discovery-admin";

export type ScanDetailState = "none" | "loading" | "error" | "ready";

export function normalizeScanSources(value: unknown): ScanSourceResult[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter(
    (item): item is ScanSourceResult =>
      item !== null && typeof item === "object",
  );
}

export function scanDetailState({
  selectedScan,
  loading,
  error,
}: {
  selectedScan: AdminScanDetail | null;
  loading: boolean;
  error: string | null;
}): ScanDetailState {
  if (loading) {
    return "loading";
  }
  if (error) {
    return "error";
  }
  if (selectedScan === null) {
    return "none";
  }
  return "ready";
}
