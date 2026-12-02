export const JOB_DISCOVERY_EMPTY_MESSAGE =
  "No job opportunities available yet. Check back when new vacancies have been added.";

export type JobDiscoveryState<T> =
  | { status: "loading" }
  | { status: "error"; message: string; retryable: true }
  | { status: "empty"; message: string }
  | { status: "ready"; jobs: T[] };

export function jobDiscoveryState<T>({
  loading,
  error,
  jobs,
}: {
  loading: boolean;
  error: string | null;
  jobs: readonly T[];
}): JobDiscoveryState<T> {
  if (loading) {
    return { status: "loading" };
  }
  if (error) {
    return { status: "error", message: error, retryable: true };
  }
  if (jobs.length === 0) {
    return { status: "empty", message: JOB_DISCOVERY_EMPTY_MESSAGE };
  }
  return { status: "ready", jobs: [...jobs] };
}
