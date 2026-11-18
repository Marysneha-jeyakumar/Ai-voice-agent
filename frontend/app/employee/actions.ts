"use server";

import { revalidatePath } from "next/cache";

import { UUID_PATTERN } from "@/lib/access";
import { backend, BackendError } from "@/lib/backend";
import { getSession, requireEmployee } from "@/lib/session";
import {
  ACCEPTED_MESSAGE,
  parsePresence,
  parseSnapshot,
  parseTransfer,
  type Availability,
  type TransferActionResult,
} from "@/lib/transfers";

export interface ActionState {
  ok: boolean;
  message: string;
}

const MEETING = ["scheduled", "done", "not_done"];
const SETTABLE = ["pending", "approved", "follow_up", "completed", "closed"];

// Backend messages are written to be shown to staff (no secrets, no raw errors). Server errors
// are replaced by a generic text, except these notification outcomes that employees can act on.
const SHOWABLE = ["email_not_configured", "notification_failed", "in_progress", "manual_reconciliation_required"];

function failure(error: unknown): ActionState {
  if (error instanceof BackendError && (error.status < 500 || SHOWABLE.includes(error.code))) {
    return { ok: false, message: error.message };
  }
  return { ok: false, message: "Something went wrong. Please try again." };
}

// The employee check runs inside every action: a server action is a public POST endpoint,
// so the page being hidden from customers is not enough.
export async function updateLead(_previous: ActionState, formData: FormData): Promise<ActionState> {
  await requireEmployee();

  const leadId = String(formData.get("lead_id") ?? "");
  const status = String(formData.get("status") ?? "");
  const notes = String(formData.get("employee_notes") ?? "");

  if (!UUID_PATTERN.test(leadId)) return { ok: false, message: "Unknown enquiry." };
  if (status && !SETTABLE.includes(status)) return { ok: false, message: "Choose a status from the list." };
  if (notes.length > 2000) return { ok: false, message: "The note is too long (2000 characters at most)." };

  try {
    await backend("PATCH", `/api/admin/leads/${leadId}`, {
      body: { ...(status ? { status } : {}), employee_notes: notes },
    });
  } catch (error) {
    return failure(error);
  }

  revalidatePath("/employee", "layout");
  return { ok: true, message: "Saved." };
}

// Record by hand whether the meeting took place. Only an employee may do this, and the
// backend refuses it for an unconfirmed appointment or a meeting that has not started.
export async function setMeetingStatus(_previous: ActionState, formData: FormData): Promise<ActionState> {
  await requireEmployee();

  const appointmentId = String(formData.get("appointment_id") ?? "");
  const value = String(formData.get("meeting_status") ?? "");
  if (!UUID_PATTERN.test(appointmentId)) return { ok: false, message: "Unknown appointment." };
  if (!MEETING.includes(value)) return { ok: false, message: "Choose done or not done." };

  try {
    await backend("PATCH", `/api/admin/appointments/${appointmentId}`, { body: { meeting_status: value } });
  } catch (error) {
    return failure(error);
  }

  revalidatePath("/employee");
  return { ok: true, message: value === "scheduled" ? "Reset." : "Saved." };
}

export async function retryNotification(_previous: ActionState, formData: FormData): Promise<ActionState> {
  await requireEmployee();

  const appointmentId = String(formData.get("appointment_id") ?? "");
  if (!UUID_PATTERN.test(appointmentId)) return { ok: false, message: "Unknown appointment." };

  try {
    const result = await backend<{ result: string }>("POST", `/api/appointments/${appointmentId}/retry-notification`);
    revalidatePath("/employee");
    return { ok: true, message: result.result === "already_sent" ? "Already sent." : "Notification sent." };
  } catch (error) {
    revalidatePath("/employee");
    return failure(error);
  }
}

// ---- human support: availability, incoming transfer requests ----------------------------------------------
//
// Every action checks the employee role itself (a server action is a public POST endpoint) and takes the
// employee's id from the verified server session, never from the browser. The backend key stays here.

const POLL_TIMEOUT_MS = 5000;

async function sessionEmployeeId(): Promise<string | null> {
  const id = (await getSession())?.user?.id ?? "";
  return UUID_PATTERN.test(id) ? id : null;
}

function refused(error: unknown): TransferActionResult {
  if (error instanceof BackendError && error.status < 500) return { ok: false, code: error.code, message: error.message };
  return { ok: false, message: "The connection to the team service failed. Retrying..." };
}

const NO_ACCOUNT: TransferActionResult = { ok: false, message: "Your account is not linked yet. Sign out and sign in again." };

export async function setAvailability(availability: Availability): Promise<TransferActionResult> {
  await requireEmployee();
  const employeeId = await sessionEmployeeId();
  if (!employeeId) return NO_ACCOUNT;
  if (availability !== "available" && availability !== "offline") return { ok: false, message: "Choose Available or Offline." };

  try {
    const presence = parsePresence(await backend("PATCH", "/api/employees/availability", { body: { employee_id: employeeId, availability }, timeoutMs: POLL_TIMEOUT_MS }));
    return presence ? { ok: true, message: "", presence } : { ok: false, message: "The availability could not be confirmed." };
  } catch (error) {
    return refused(error);
  }
}

export async function sendHeartbeat(): Promise<TransferActionResult> {
  await requireEmployee();
  const employeeId = await sessionEmployeeId();
  if (!employeeId) return NO_ACCOUNT;

  try {
    const presence = parsePresence(await backend("POST", "/api/employees/heartbeat", { body: { employee_id: employeeId }, timeoutMs: POLL_TIMEOUT_MS }));
    return presence ? { ok: true, message: "", presence } : { ok: false, message: "The availability could not be confirmed." };
  } catch (error) {
    return refused(error);
  }
}

export async function pollTransfers(): Promise<TransferActionResult> {
  await requireEmployee();
  const employeeId = await sessionEmployeeId();
  if (!employeeId) return NO_ACCOUNT;

  try {
    const snapshot = parseSnapshot(await backend("GET", "/api/transfers/pending", { query: { employee_id: employeeId }, timeoutMs: POLL_TIMEOUT_MS }));
    return snapshot ? { ok: true, message: "", snapshot, presence: snapshot.presence } : { ok: false, message: "Incoming calls could not be checked." };
  } catch (error) {
    return refused(error);
  }
}

export async function acceptTransfer(transferId: string): Promise<TransferActionResult> {
  await requireEmployee();
  const employeeId = await sessionEmployeeId();
  if (!employeeId) return NO_ACCOUNT;
  if (!UUID_PATTERN.test(transferId)) return { ok: false, message: "Unknown request." };

  try {
    const transfer = parseTransfer(await backend("POST", `/api/transfers/${transferId}/accept`, { body: { employee_id: employeeId }, timeoutMs: 10_000 }));
    return transfer ? { ok: true, message: ACCEPTED_MESSAGE, transfer } : { ok: false, message: "The acceptance could not be confirmed." };
  } catch (error) {
    return refused(error);
  }
}

export async function declineTransfer(transferId: string): Promise<TransferActionResult> {
  await requireEmployee();
  const employeeId = await sessionEmployeeId();
  if (!employeeId) return NO_ACCOUNT;
  if (!UUID_PATTERN.test(transferId)) return { ok: false, message: "Unknown request." };

  try {
    await backend("POST", `/api/transfers/${transferId}/decline`, { body: { employee_id: employeeId }, timeoutMs: 10_000 });
    return { ok: true, message: "Declined." };
  } catch (error) {
    return refused(error);
  }
}
