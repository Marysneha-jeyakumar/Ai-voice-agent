import Link from "next/link";
import { Video } from "lucide-react";

import { dashboardHref } from "@/components/employee/tabs";
import { Button, Card, DefinitionList, EmptyState, ErrorMessage, Input, Pagination, Select, StatCard, StatusBadge, Table, Td, Th } from "@/components/ui";
import { ResolutionForm } from "@/components/employee/resolution-form";
import { BackendError, describeBackendError, type CallItem, type TransferAttempt } from "@/lib/backend";
import { PAGE_SIZE, getCall, getCallStats, getCalls, type CallFilters } from "@/lib/data";
import { requireEmployee } from "@/lib/session";
import {
  CALL_OUTCOME_LABELS,
  CALL_STATUS_LABELS,
  END_REASON_LABELS,
  LANGUAGE_LABELS,
  RESOLUTION_LABELS,
  TRANSFER_STATUS_LABELS,
  durationText,
  handlingText,
  callTitle,
  callerName,
  formatDateTime,
  formatDuration,
  formatRange,
  label,
} from "@/lib/format";

export interface CallParams extends CallFilters {
  page: number;
  call?: string;
}

const FILTER_KEYS = ["search", "status", "outcome", "caller_type", "language", "follow_up", "from", "to"] as const;

/** The existing Call History section of the one employee dashboard: every call attempt, from PostgreSQL. */
export async function CallsSection({ params }: { params: CallParams }) {
  const { page, call } = params;
  const filters = Object.fromEntries(FILTER_KEYS.map((key) => [key, params[key] ?? ""])) as Record<(typeof FILTER_KEYS)[number], string>;
  const here = { tab: "calls", ...filters, page: page > 1 ? page : undefined };
  const filtered = FILTER_KEYS.some((key) => filters[key]);

  let data;
  let stats;
  try {
    [data, stats] = await Promise.all([getCalls({ ...filters, page }), getCallStats()]);
  } catch (error) {
    if (!(error instanceof BackendError)) throw error;
    return <ErrorMessage>The call history could not be loaded. {describeBackendError(error)}</ErrorMessage>;
  }

  return (
    <>
      {call && <CallPanel callId={call} closeHref={dashboardHref(here)} />}

      <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-6">
        <StatCard label="Call attempts" value={stats.total_calls} />
        <StatCard label="Connected calls" value={stats.connected_calls} />
        <StatCard label="Conversations" value={stats.meaningful_conversations} />
        <StatCard label="No conversation" value={stats.calls_without_conversation} />
        <StatCard label="Failed connections" value={stats.failed_connections} />
        <StatCard label="Demos booked" value={stats.demo_bookings} />
      </div>

      <form className="mb-4 flex flex-wrap items-end gap-2" role="search">
        <input type="hidden" name="tab" value="calls" />
        <label className="grid gap-1 text-sm font-medium text-slate-700">Search
          <Input name="search" defaultValue={filters.search} placeholder="CALL-000012 or a name" className="w-48" />
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">Call status
          <Select name="status" defaultValue={filters.status}>
            <option value="">All</option>
            {Object.entries(CALL_STATUS_LABELS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </Select>
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">Outcome
          <Select name="outcome" defaultValue={filters.outcome}>
            <option value="">All</option>
            {Object.entries(CALL_OUTCOME_LABELS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </Select>
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">Caller
          <Select name="caller_type" defaultValue={filters.caller_type}>
            <option value="">All</option>
            <option value="guest">Guest</option>
            <option value="registered">Registered</option>
          </Select>
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">Language
          <Select name="language" defaultValue={filters.language}>
            <option value="">All</option>
            {Object.entries(LANGUAGE_LABELS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </Select>
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">Follow-up
          <Select name="follow_up" defaultValue={filters.follow_up}>
            <option value="">All</option>
            <option value="yes">Requested</option>
            <option value="no">Not requested</option>
          </Select>
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">From
          <Input type="date" name="from" defaultValue={filters.from} />
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">To
          <Input type="date" name="to" defaultValue={filters.to} />
        </label>
        <Button type="submit">Filter</Button>
      </form>

      {data.items.length === 0 ? (
        <EmptyState title="No calls found" text={filtered ? "Try different filters." : "Every call attempt appears here, even when the caller shares no details."} />
      ) : (
        <>
          <Table>
            <thead>
              <tr><Th>Call</Th><Th>Caller</Th><Th>Type</Th><Th>Handling</Th><Th>Date and time</Th><Th>Duration</Th><Th>Language</Th><Th>Status</Th><Th>Outcome</Th><Th>Follow-up</Th><Th /></tr>
            </thead>
            <tbody>
              {data.items.map((item) => (
                <tr key={item.id} className={item.id === call ? "bg-blue-50" : undefined}>
                  <Td className="font-medium">{item.call_reference}</Td>
                  <Td>{callerName(item)}</Td>
                  <Td>{item.caller_type === "registered" ? "Registered" : "Guest"}</Td>
                  <Td>{handlingText(item.handling_type, item.human_requested)}</Td>
                  <Td>{formatDateTime(item.started_at)}</Td>
                  <Td>{formatDuration(item.duration_seconds)}</Td>
                  <Td>{LANGUAGE_LABELS[item.language ?? ""] ?? "-"}</Td>
                  <Td><StatusBadge status={item.status} text={CALL_STATUS_LABELS[item.status]} /></Td>
                  <Td>{item.outcome ? <StatusBadge status={item.outcome} text={CALL_OUTCOME_LABELS[item.outcome]} /> : "-"}</Td>
                  <Td>{item.follow_up_required ? "Yes" : "No"}</Td>
                  <Td><Link className="font-medium text-brand underline" href={dashboardHref({ ...here, call: item.id })}>View details</Link></Td>
                </tr>
              ))}
            </tbody>
          </Table>
          <Pagination page={page} total={data.total} pageSize={PAGE_SIZE} hrefFor={(target) => dashboardHref({ ...here, page: target, call })} />
        </>
      )}
    </>
  );
}

async function CallPanel({ callId, closeHref }: { callId: string; closeHref: string }) {
  let call: CallItem;
  try {
    call = (await getCall(callId)).call;
  } catch (error) {
    return (
      <div className="mb-4">
        <ErrorMessage>{error instanceof BackendError && error.status === 404 ? "That call was not found." : "The call could not be loaded."} <Link href={closeHref} className="underline">Close</Link></ErrorMessage>
      </div>
    );
  }

  const named = call.customer_name ?? call.account_name ?? call.account_email;
  // The signed-in employee's id (server side only): only the employee who took a call may edit its notes.
  const me = (await requireEmployee()).user.id ?? "";

  return (
    <section aria-label="Call details" className="mb-6 rounded-xl border-2 border-brand/30 bg-white p-4 shadow-sm sm:p-5">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">{callTitle(call)}</h2>
          <p className="text-sm text-slate-600">Started {formatDateTime(call.started_at)}</p>
        </div>
        <div className="flex items-center gap-3">
          <StatusBadge status={call.status} text={CALL_STATUS_LABELS[call.status]} />
          <Link href={closeHref} className="text-sm font-medium text-brand underline">Close</Link>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Caller">
          <DefinitionList items={[
            ["Caller", named ?? "Anonymous"],
            ["Type", call.caller_type === "registered" ? "Registered account" : "Guest"],
            ["Customer profile", call.customer_id ? (call.customer_name ?? "Linked") : "None (nothing was saved for this caller)"],
            ["Account", call.caller_type === "registered" ? (call.account_email ?? call.account_name ?? "Not provided") : "Not applicable"],
            ["Language", LANGUAGE_LABELS[call.language ?? ""] ?? "Unknown"],
            ["Customer spoke", call.customer_spoke == null ? "Unknown" : call.customer_spoke ? "Yes" : "No"],
          ]} />
        </Card>
        <Card title="Call">
          <DefinitionList items={[
            ["Status", CALL_STATUS_LABELS[call.status] ?? label(call.status)],
            ["Outcome", call.outcome ? (CALL_OUTCOME_LABELS[call.outcome] ?? label(call.outcome)) : "Unknown"],
            ["End reason", call.end_reason ? (END_REASON_LABELS[call.end_reason] ?? label(call.end_reason)) : "Unknown"],
            ["Connected", call.connected_at ? formatDateTime(call.connected_at) : "Never connected"],
            ["Ended", call.ended_at ? formatDateTime(call.ended_at) : "Not recorded"],
            ["Duration", call.duration_seconds == null ? "Unknown" : formatDuration(call.duration_seconds)],
            ["Follow-up requested", call.follow_up_required ? "Yes" : "No"],
          ]} />
        </Card>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="Summary">
          {call.summary ? (
            <>
              <p className="text-sm text-slate-900">{call.summary}</p>
              {call.key_points && call.key_points.length > 0 && (
                <ul className="mt-3 list-disc pl-5 text-sm text-slate-800">
                  {call.key_points.map((point) => <li key={point}>{point}</li>)}
                </ul>
              )}
              <dl className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
                <div><dt className="text-xs font-medium uppercase tracking-wide text-slate-500">Purpose</dt><dd>{call.call_purpose ?? "Unknown"}</dd></div>
                <div><dt className="text-xs font-medium uppercase tracking-wide text-slate-500">Interested in</dt><dd>{call.interested_service ? label(call.interested_service) : "Unknown"}</dd></div>
                <div><dt className="text-xs font-medium uppercase tracking-wide text-slate-500">Sentiment</dt><dd>{label(call.sentiment)}</dd></div>
                <div><dt className="text-xs font-medium uppercase tracking-wide text-slate-500">Suggested next action</dt><dd>{call.next_action ?? "None"}</dd></div>
              </dl>
            </>
          ) : (
            <p className="text-sm text-slate-600">
              {call.summary_status === "failed" ? "The summary could not be generated for this call."
                : call.summary_status === "skipped" ? "No summary was made for this call."
                : call.status === "connecting" || call.status === "in_progress" ? "The summary appears when the call ends."
                : "No summary is available."}
            </p>
          )}
        </Card>
        {call.human && <HumanAssistance call={call} me={me} />}
        <Card title="Related records">
          <DefinitionList items={[
            ["Enquiry", call.lead_id ? (
              <Link key="lead" className="font-medium text-brand underline" href={dashboardHref({ tab: "customers", lead: call.lead_id })}>View enquiry ({label(call.lead_status)})</Link>
            ) : "Not applicable"],
            ["Appointment", call.appointment_id && call.appointment_start_at && call.appointment_end_at
              ? `${formatRange(call.appointment_start_at, call.appointment_end_at, call.appointment_timezone ?? undefined)} (${label(call.appointment_status)})`
              : "Not applicable"],
            ["Google Meet", call.meet_url ? (
              <a key="meet" className="inline-flex items-center gap-1 font-medium text-brand underline" href={call.meet_url} target="_blank" rel="noopener noreferrer"><Video className="size-4" aria-hidden /> Open</a>
            ) : "Not applicable"],
          ]} />
        </Card>
      </div>
    </section>
  );
}

/** Every request for a team member on this call (the call row is never duplicated), the derived durations,
 * the assigned employee's own notes, and a small cleanup indicator. */
function HumanAssistance({ call, me }: { call: CallItem; me: string }) {
  const human = call.human;
  if (!human) return null;
  const connected = human.attempts.find((attempt) => attempt.connected_at);
  const d = human.durations;

  return (
    <Card title="Human assistance" className="lg:col-span-2">
      <p className="mb-3 text-sm text-slate-800">
        <span className="font-medium">{handlingText(call.handling_type, call.human_requested)}</span>
        {call.handling_type === "ai_only" && " - a team member was requested but never connected."}
      </p>

      <div className="grid gap-3">
        {human.attempts.map((attempt, index) => <AttemptRow key={attempt.transfer_id} attempt={attempt} number={index + 1} total={human.attempts.length} />)}
      </div>

      {connected && (
        <>
          <h3 className="mb-2 mt-4 text-sm font-semibold text-slate-900">Time</h3>
          <DefinitionList items={[
            ["Total call", durationText(d.total_seconds)],
            ["Before a team member connected", durationText(d.time_to_human_seconds)],
            ["Waiting for a team member", durationText(d.transfer_wait_seconds)],
            ["Employee connecting", durationText(d.employee_connection_seconds)],
            ["Team member conversation", durationText(d.human_conversation_seconds)],
          ]} />
          {d.timeline.length > 0 && (
            <p className="mt-2 text-xs text-slate-500">
              {d.timeline.map((part) => `${part.label}: ${durationText(part.seconds)}`).join(" · ")}. The waiting time overlaps the assistant&apos;s conversation and is not added to it. The exact moment the assistant left is not recorded.
            </p>
          )}

          <h3 className="mb-2 mt-4 text-sm font-semibold text-slate-900">Employee notes</h3>
          {connected.resolution_status ? (
            <DefinitionList items={[
              ["Resolution", RESOLUTION_LABELS[connected.resolution_status] ?? label(connected.resolution_status)],
              ["Summary", connected.resolution_summary ?? "None"],
              ["Next action", connected.resolution_next_action ?? "None"],
              ["Saved by", `${connected.resolution_by_name ?? "A team member"}${connected.resolution_at ? `, ${formatDateTime(connected.resolution_at)}` : ""}`],
            ]} />
          ) : (
            <p className="text-sm text-slate-600">No notes yet. Notes are optional.</p>
          )}
          {connected.assigned_employee_id === me && (
            <div className="mt-3 rounded-lg border border-slate-200 p-3">
              <ResolutionForm transferId={connected.transfer_id} status={connected.resolution_status} summary={connected.resolution_summary} nextAction={connected.resolution_next_action} />
            </div>
          )}
        </>
      )}
    </Card>
  );
}

function AttemptRow({ attempt, number, total }: { attempt: TransferAttempt; number: number; total: number }) {
  return (
    <div className="rounded-lg border border-slate-200 p-3 text-sm">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <span className="font-medium">{total > 1 ? `Request ${number}` : "Request"}</span>
        <StatusBadge status={attempt.status} text={TRANSFER_STATUS_LABELS[attempt.status] ?? label(attempt.status)} />
        {attempt.cleanup_notice && <span className="text-xs text-amber-800">{attempt.cleanup_notice}</span>}
      </div>
      <DefinitionList items={[
        ["Reason", attempt.reason],
        ["Assigned employee", attempt.assigned_employee_name ?? "None"],
        ["Requested", formatDateTime(attempt.requested_at)],
        ["Accepted", attempt.accepted_at ? formatDateTime(attempt.accepted_at) : "Not accepted"],
        ["Connected", attempt.connected_at ? formatDateTime(attempt.connected_at) : "Never connected"],
        ["Ended", attempt.ended_at ? formatDateTime(attempt.ended_at) : "Not recorded"],
        ...(attempt.failure_reason && !attempt.connected_at ? ([["Why it did not connect", label(attempt.failure_reason)]] as [string, string][]) : []),
      ]} />
    </div>
  );
}

