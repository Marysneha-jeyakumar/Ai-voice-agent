import "server-only";

// The ONLY place the website talks to FastAPI. Server-side only: the shared key never
// reaches a browser. These are fixed, typed calls, not a generic proxy: callers cannot
// choose a path, and every public function in lib/data.ts checks the user's session first.

export class BackendError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

/** A plain-language reason for staff, chosen by what actually went wrong. No secrets, no raw errors. */
export function describeBackendError(error: BackendError): string {
  if (error.code === "unreachable" || error.code === "not_configured") {
    return "The backend could not be reached. Check that it is running and that BACKEND_API_URL and AGENT_API_KEY are set in frontend/.env.local.";
  }
  if (error.status === 401) return "The backend refused the key. AGENT_API_KEY in frontend/.env.local must match backend/.env.";
  if (error.status >= 500) {
    return "The backend answered with an error. If this is a new install or an update, run `uv run alembic upgrade head` in the backend folder, then reload.";
  }
  return error.message;
}

function config(): { url: string; key: string } {
  const url = (process.env.BACKEND_API_URL ?? "").trim().replace(/\/$/, "");
  const key = (process.env.AGENT_API_KEY ?? "").trim();
  if (!url || !key) throw new BackendError(503, "not_configured", "The backend is not configured.");
  return { url, key };
}

export async function backend<T>(
  method: "GET" | "POST" | "PATCH" | "PUT",
  path: string,
  options: { query?: Record<string, string | number | boolean | undefined>; body?: unknown; timeoutMs?: number } = {},
): Promise<T> {
  const { url, key } = config();
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(options.query ?? {})) {
    if (value !== undefined && value !== "") query.set(name, String(value));
  }

  let response: Response;
  try {
    response = await fetch(`${url}${path}${query.size ? `?${query}` : ""}`, {
      method,
      headers: { "X-Agent-API-Key": key, ...(options.body ? { "Content-Type": "application/json" } : {}) },
      body: options.body ? JSON.stringify(options.body) : undefined,
      cache: "no-store",
      signal: AbortSignal.timeout(options.timeoutMs ?? 15_000),
    });
  } catch {
    throw new BackendError(503, "unreachable", "The backend could not be reached.");
  }

  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    /* not JSON */
  }

  if (!response.ok) {
    const body = (data ?? {}) as { error?: string; message?: string };
    throw new BackendError(response.status, body.error ?? "error", body.message ?? "The request failed.");
  }

  return data as T;
}

/**
 * Records the call attempt the moment the website accepts it, before LiveKit connects. The room
 * name is the call's stable id: the voice agent later starts the SAME record (it never creates a
 * second one). The user id comes only from the signed-in server session, never from the browser.
 * Never throws and never delays the call for long: if the backend is down the agent creates the
 * record itself when it joins.
 */
export async function recordCallAttempt(call: { room: string; language: string; userId?: string }): Promise<void> {
  try {
    await backend("POST", "/api/calls/start", {
      body: {
        session_id: call.room,
        status: "connecting",
        language: call.language,
        ...(call.userId && /^[0-9a-f-]{36}$/i.test(call.userId) ? { user_id: call.userId } : {}),
      },
      timeoutMs: 3_000,
    });
  } catch {
    /* the call still goes ahead */
  }
}

// ---- response shapes (what FastAPI returns) ----------------------------------------------

export interface LeadItem {
  lead_id: string;
  customer_id: string;
  customer_name: string;
  email: string | null;
  phone: string | null;
  phone_confirmed: boolean;
  company_name: string | null;
  interested_service: string | null;
  status: string;
  follow_up_required: boolean;
  has_appointment: boolean;
  created_at: string;
}

export interface Paged<T> {
  total: number;
  limit: number;
  offset: number;
  items: T[];
}

export interface AppointmentItem {
  appointment_id: string;
  customer_id: string;
  lead_id: string | null;
  customer_name: string;
  email: string | null;
  interested_service: string | null;
  start_at: string;
  end_at: string;
  timezone: string;
  status: string;
  meet_url: string | null;
  customer_invitation_status: string;
  team_notification_status: string;
  customer_email_status: string;
  meeting_status: string;
  meeting_marked_at: string | null;
  invitation_email: string | null;
}

export interface LeadDetail extends LeadItem {
  preferred_language: string | null;
  enquiry_type: string;
  enquiry_notes: string | null;
  demo_requested: boolean;
  follow_up_requested: boolean;
  employee_notes: string | null;
  appointment: AppointmentItem | null;
  human_transfer: { transfer_id: string; status: string; reason: string; requested_at: string; call_reference: string } | null;
  latest_call: {
    call_id: string;
    started_at: string;
    status: string;
    summary_status: string;
    call_purpose: string | null;
    summary: string | null;
    key_points: string[] | null;
    sentiment: string | null;
    outcome: string | null;
  } | null;
}

export interface CallItem {
  id: string;
  call_number: number;
  call_reference: string;
  caller_type: "guest" | "registered";
  customer_id: string | null;
  customer_name: string | null;
  account_name: string | null;
  account_email: string | null;
  lead_id: string | null;
  lead_status: string | null;
  appointment_id: string | null;
  appointment_start_at: string | null;
  appointment_end_at: string | null;
  appointment_timezone: string | null;
  appointment_status: string | null;
  meet_url: string | null;
  started_at: string;
  connected_at: string | null;
  ended_at: string | null;
  duration_seconds: number | null;
  end_reason: string | null;
  user_turn_count: number | null;
  customer_spoke: boolean | null;
  language: string | null;
  call_purpose: string | null;
  summary: string | null;
  key_points: string[] | null;
  interested_service: string | null;
  sentiment: string | null;
  outcome: string | null;
  follow_up_required: boolean;
  next_action: string | null;
  status: string;
  summary_status: string;
  handling_type: "ai_only" | "ai_human";
  human_requested: boolean;
  human: { attempts: TransferAttempt[]; durations: CallDurations } | null;
}

export interface TransferAttempt {
  transfer_id: string;
  status: string;
  reason: string;
  handoff_summary: string | null;
  requested_at: string;
  accepted_at: string | null;
  connected_at: string | null;
  ended_at: string | null;
  failure_reason: string | null;
  assigned_employee_id: string | null;
  assigned_employee_name: string | null;
  resolution_status: string | null;
  resolution_summary: string | null;
  resolution_next_action: string | null;
  resolution_by_name: string | null;
  resolution_at: string | null;
  /** A small operational note only ("Call cleanup pending."), never infrastructure detail. */
  cleanup_notice: string | null;
}

export interface CallDurations {
  total_seconds: number | null;
  time_to_human_seconds: number | null;
  transfer_wait_seconds: number | null;
  employee_connection_seconds: number | null;
  human_conversation_seconds: number | null;
  timeline: { label: string; seconds: number }[];
}

export interface CallStats {
  total_calls: number;
  connected_calls: number;
  meaningful_conversations: number;
  calls_without_conversation: number;
  failed_connections: number;
  demo_bookings: number;
}

export interface Stats {
  total_customers: number;
  pending_enquiries: number;
  confirmed_demonstrations: number;
  needs_follow_up: number;
  recent_enquiries: LeadItem[];
}

export interface PortalAppointment {
  appointment_id: string;
  start_at: string;
  end_at: string;
  timezone: string;
  status: string;
  meet_url: string | null;
  interested_service: string | null;
}
