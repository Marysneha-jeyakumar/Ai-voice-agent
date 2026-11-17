// Display helpers. Times are shown in the appointment's own timezone (Asia/Colombo).

export const BUSINESS_TIMEZONE = "Asia/Colombo";

export function formatDateTime(iso: string | null | undefined, timeZone: string = BUSINESS_TIMEZONE): string {
  if (!iso) return "-";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "-";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone,
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatDate(iso: string, timeZone: string = BUSINESS_TIMEZONE): string {
  return new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "short", day: "2-digit", month: "short", year: "numeric" }).format(new Date(iso));
}

export function formatTimeRange(startIso: string, endIso: string, timeZone: string = BUSINESS_TIMEZONE): string {
  const time = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hour12: false });
  return `${time.format(new Date(startIso))} to ${time.format(new Date(endIso))}`;
}

export function formatRange(startIso: string, endIso: string, timeZone: string = BUSINESS_TIMEZONE): string {
  const end = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(endIso));
  return `${formatDateTime(startIso, timeZone)} to ${end}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return "-";
  const minutes = Math.floor(seconds / 60);
  return minutes > 0 ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
}

export const LEAD_STATUS_LABELS: Record<string, string> = {
  pending: "Pending",
  approved: "Approved",
  demo_booked: "Demo booked",
  follow_up: "Needs follow-up",
  completed: "Completed",
  closed: "Closed",
};

export const LANGUAGE_LABELS: Record<string, string> = { en: "English", ta: "Tamil", si: "Sinhala" };

export function label(value: string | null | undefined): string {
  if (!value) return "-";
  return value.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}
