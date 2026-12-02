export function formatPublicationDate(
  value: string | null | undefined,
): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(date);
}

export function postedFreshness(
  value: string | null | undefined,
  now: Date = new Date(),
): string {
  if (!value) return "Date unavailable";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Date unavailable";

  const hours = (now.getTime() - date.getTime()) / 3_600_000;
  if (hours < 0) return "Date unavailable";
  if (hours < 24) return "Posted today";

  const days = Math.floor(hours / 24);
  if (days === 1) return "Posted 1 day ago";
  if (days === 2) return "Posted 2 days ago";
  if (days <= 7) return "Posted within the last 7 days";
  return "Posted over 7 days ago";
}
