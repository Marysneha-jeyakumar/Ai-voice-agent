import "server-only";

import { backend, type AppointmentItem, type CallItem, type CallStats, type LeadDetail, type LeadItem, type Paged, type PortalAppointment, type Stats } from "@/lib/backend";
import { UUID_PATTERN } from "@/lib/access";
import { callDateRange } from "@/lib/format";
import { requireEmployee, requireUser } from "@/lib/session";

// Every function here checks the session first. Employee functions need an employee;
// customer functions use the signed-in user's OWN id, never one supplied by the browser.

export const PAGE_SIZE = 25;

function offset(page: number): number {
  return (Math.max(1, Math.floor(page) || 1) - 1) * PAGE_SIZE;
}

function uuid(value: string): string {
  if (!UUID_PATTERN.test(value)) throw new Error("Invalid id");
  return value;
}

export async function getStats() {
  await requireEmployee();
  return backend<Stats>("GET", "/api/admin/stats");
}

export async function getLeads(filters: { search?: string; status?: string; page?: number }) {
  await requireEmployee();
  return backend<Paged<LeadItem>>("GET", "/api/admin/leads", {
    query: { search: filters.search, status: filters.status, limit: PAGE_SIZE, offset: offset(filters.page ?? 1) },
  });
}

export async function getLead(leadId: string) {
  await requireEmployee();
  return backend<{ lead: LeadDetail }>("GET", `/api/admin/leads/${uuid(leadId)}`);
}

export async function getAppointments(filters: { status?: string; page?: number }) {
  await requireEmployee();
  return backend<Paged<AppointmentItem>>("GET", "/api/admin/appointments", {
    query: { status: filters.status, limit: PAGE_SIZE, offset: offset(filters.page ?? 1) },
  });
}

export async function getMyAppointments() {
  const session = await requireUser();
  // No linked account id (the backend was down at sign-in): show nothing, never guess.
  if (!session.user.id) return { items: [] as PortalAppointment[] };
  return backend<{ items: PortalAppointment[] }>("GET", "/api/portal/appointments", { query: { user_id: session.user.id } });
}

export interface CallFilters {
  search?: string;
  status?: string;
  outcome?: string;
  caller_type?: string;
  language?: string;
  follow_up?: string;
  from?: string;
  to?: string;
  page?: number;
}

/** Every call, newest first (anonymous and failed ones included), one page at a time. */
export async function getCalls(filters: CallFilters) {
  await requireEmployee();
  return backend<Paged<CallItem>>("GET", "/api/calls", {
    query: {
      search: filters.search,
      status: filters.status,
      outcome: filters.outcome,
      caller_type: filters.caller_type,
      language: filters.language,
      follow_up_required: filters.follow_up === "yes" ? true : filters.follow_up === "no" ? false : undefined,
      ...callDateRange(filters.from, filters.to),
      limit: PAGE_SIZE,
      offset: offset(filters.page ?? 1),
    },
  });
}

export async function getCall(callId: string) {
  await requireEmployee();
  return backend<{ call: CallItem }>("GET", `/api/calls/${uuid(callId)}`);
}

export async function getCallStats() {
  await requireEmployee();
  return backend<CallStats>("GET", "/api/calls/stats");
}
