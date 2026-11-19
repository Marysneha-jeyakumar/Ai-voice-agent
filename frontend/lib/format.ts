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

/** True when the invitation went to a different address than the customer record's email. */
export function invitationDiffers(customerEmail: string | null, invitationEmail: string | null): boolean {
  if (!invitationEmail) return false;
  return (customerEmail ?? "").trim().toLowerCase() !== invitationEmail.trim().toLowerCase();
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

// ---- call history ----------------------------------------------------------------------------------

export const CALL_STATUS_LABELS: Record<string, string> = {
  connecting: "Connecting",
  in_progress: "In progress",
  completed: "Completed",
  disconnected: "Disconnected",
  failed: "Failed",
};

export const CALL_OUTCOME_LABELS: Record<string, string> = {
  no_conversation: "No conversation",
  general_enquiry: "General enquiry",
  service_interest: "Service interest",
  demo_requested: "Demo requested",
  demo_booked: "Demo booked",
  follow_up_required: "Follow-up requested",
  no_action: "No action",
  unknown: "Unknown",
};

export const END_REASON_LABELS: Record<string, string> = {
  user_ended: "Ended by the customer",
  participant_disconnected: "Customer left the call",
  network_error: "Network error",
  connection_failed: "Voice session never connected",
  agent_unavailable: "Assistant unavailable",
  inactivity_timeout: "Inactivity timeout",
  maximum_duration: "Maximum duration",
  agent_error: "Assistant error",
  unknown: "Unknown",
};

interface CallNames {
  call_reference: string;
  customer_name: string | null;
  account_name: string | null;
  account_email: string | null;
}

/** The person's name when one is known, otherwise "Anonymous". Never an invented name. */
export function callerName(call: CallNames): string {
  return call.customer_name ?? call.account_name ?? call.account_email ?? "Anonymous";
}

/** "Anonymous - CALL-000001" for an unidentified caller, the name and reference otherwise. */
export function callTitle(call: CallNames): string {
  return `${callerName(call)} - ${call.call_reference}`;
}

/** A dashboard date range (business timezone, inclusive) as the ISO times the call list API takes. */
export function callDateRange(from: string | undefined, to: string | undefined): { started_from?: string; started_to?: string } {
  const day = /^\d{4}-\d{2}-\d{2}$/;
  return {
    ...(from && day.test(from) ? { started_from: `${from}T00:00:00+05:30` } : {}),
    ...(to && day.test(to) ? { started_to: `${to}T23:59:59+05:30` } : {}),
  };
}

// ---- human assistance in call history ----------------------------------------------------------------

export const HANDLING_LABELS: Record<string, string> = { ai_only: "AI only", ai_human: "AI + Human" };

export const TRANSFER_STATUS_LABELS: Record<string, string> = {
  waiting: "Waiting",
  accepted: "Accepted",
  connecting: "Connecting",
  connected: "Connected",
  completed: "Completed",
  cancelled: "Cancelled",
  declined: "Declined",
  timed_out: "No answer",
  failed: "Failed",
  unavailable: "Nobody available",
};

export const RESOLUTION_LABELS: Record<string, string> = {
  resolved: "Resolved",
  follow_up_required: "Follow-up required",
  unresolved: "Unresolved",
};

/** A duration, or "Not available" when it could not be worked out reliably (never a guess or a negative). */
export function durationText(seconds: number | null | undefined): string {
  return seconds == null || seconds < 0 ? "Not available" : formatDuration(seconds);
}

/** For the call table: only a real human connection is "AI + Human". */
export function handlingText(handling: string, humanRequested: boolean): string {
  const base = HANDLING_LABELS[handling] ?? "AI only";
  return handling === "ai_only" && humanRequested ? `${base} (human requested)` : base;
}

