// Human support on the employee dashboard: the shapes the backend returns and the small rules the
// panel follows. No imports, no secrets, no server code: safe in the browser and easy to test.

export type Availability = "available" | "offline";
/** What the BACKEND says. The browser never decides busy or available. */
export type PresenceStatus = "available" | "offline" | "busy";

export interface Presence {
  availability: Availability;
  status: PresenceStatus;
  last_seen_at: string | null;
  heartbeat_seconds: number;
  expiry_seconds: number;
  support_open: boolean;
}

export interface IncomingTransfer {
  transfer_id: string;
  status: string;
  call_reference: string;
  /** The saved customer's name only when a profile is linked; otherwise null (shown as Anonymous). */
  caller_name: string | null;
  language: string | null;
  interested_service: string | null;
  reason: string;
  handoff_summary: string | null;
  expires_at: string;
  seconds_remaining: number;
  accepted_at: string | null;
  connect_deadline_at: string | null;
}

export interface TransferSnapshot {
  presence: Presence;
  incoming: IncomingTransfer[];
  active: IncomingTransfer | null;
}

/** What every action returns to the panel. `code` is the backend's reason when it refused. */
export interface TransferActionResult {
  ok: boolean;
  message: string;
  code?: string;
  presence?: Presence;
  snapshot?: TransferSnapshot;
  transfer?: IncomingTransfer;
}

/** How often incoming requests are looked for while available. */
export const POLL_MS = 3000;
/** Used only until the backend's own heartbeat interval is known. */
export const DEFAULT_HEARTBEAT_MS = 10_000;

export const ACCEPTED_MESSAGE = "Call accepted — awaiting human connection.";

/** Heartbeat and polling run only while the backend says the employee can receive or hold a call. */
export function shouldRun(presence: Presence | null): boolean {
  return presence !== null && (presence.status === "available" || presence.status === "busy");
}

export function heartbeatMs(presence: Presence | null): number {
  const seconds = presence?.heartbeat_seconds;
  return typeof seconds === "number" && seconds >= 1 ? seconds * 1000 : DEFAULT_HEARTBEAT_MS;
}

export function presenceText(presence: Presence | null): string {
  if (!presence) return "Checking...";
  return presence.status === "busy" ? "Busy" : presence.status === "available" ? "Available" : "Offline";
}

export function callerLabel(item: Pick<IncomingTransfer, "caller_name">): string {
  return item.caller_name?.trim() ? item.caller_name : "Anonymous";
}

/** Whole seconds left until an ISO deadline (never negative). Display only: the backend decides. */
export function secondsLeft(deadlineIso: string | null, nowMs: number): number {
  if (!deadlineIso) return 0;
  const end = Date.parse(deadlineIso);
  return Number.isNaN(end) ? 0 : Math.max(0, Math.ceil((end - nowMs) / 1000));
}

/** Backend refusals that mean the request is gone for this employee: remove it from the screen. */
const GONE = ["already_assigned", "request_expired", "request_cancelled", "request_closed", "transfer_not_found"];
export function requestIsGone(code: string | undefined): boolean {
  return code !== undefined && GONE.includes(code);
}

export function withoutTransfer(list: IncomingTransfer[], id: string): IncomingTransfer[] {
  return list.filter((item) => item.transfer_id !== id);
}

const SAFE_MESSAGES: Record<string, string> = {
  already_assigned: "This call has already been accepted by another team member.",
  request_expired: "This request has expired.",
  request_cancelled: "The customer is no longer waiting.",
  employee_busy: "You already have an accepted call.",
  employee_unavailable: "Set yourself Available to accept calls.",
};

/** The line shown for a refused action: a known reason, else the backend's staff-safe text. */
export function refusalText(code: string | undefined, fallback: string): string {
  return (code && SAFE_MESSAGES[code]) || fallback;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isPresence(value: unknown): value is Presence {
  return (
    isObject(value) &&
    (value.status === "available" || value.status === "offline" || value.status === "busy") &&
    (value.availability === "available" || value.availability === "offline") &&
    typeof value.heartbeat_seconds === "number" &&
    typeof value.support_open === "boolean"
  );
}

function isTransfer(value: unknown): value is IncomingTransfer {
  return isObject(value) && typeof value.transfer_id === "string" && typeof value.call_reference === "string" && typeof value.expires_at === "string";
}

/** Accepts only a well-formed backend answer; anything else is treated as a failed request. */
export function parseSnapshot(raw: unknown): TransferSnapshot | null {
  if (!isObject(raw) || !isPresence(raw.presence) || !Array.isArray(raw.incoming)) return null;
  if (!raw.incoming.every(isTransfer)) return null;
  if (raw.active !== null && raw.active !== undefined && !isTransfer(raw.active)) return null;
  return { presence: raw.presence, incoming: raw.incoming, active: (raw.active as IncomingTransfer | null | undefined) ?? null };
}

export function parsePresence(raw: unknown): Presence | null {
  return isObject(raw) && isPresence(raw.presence) ? raw.presence : null;
}

export function parseTransfer(raw: unknown): IncomingTransfer | null {
  return isObject(raw) && isTransfer(raw.transfer) ? raw.transfer : null;
}
