import "server-only";

import { backend, type AppointmentItem, type LeadDetail, type LeadItem, type Paged, type PortalAppointment, type Stats } from "@/lib/backend";
import { UUID_PATTERN } from "@/lib/access";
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
