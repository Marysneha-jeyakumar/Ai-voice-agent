import Link from "next/link";
import { Video } from "lucide-react";

import { dashboardHref } from "@/components/employee/tabs";
import { LeadEditor } from "@/components/lead-editor";
import { MeetingControl } from "@/components/meeting-control";
import { Button, Card, DefinitionList, EmptyState, ErrorMessage, Input, Pagination, Select, StatusBadge, Table, Td, Th } from "@/components/ui";
import { BackendError, describeBackendError } from "@/lib/backend";
import { PAGE_SIZE, getLead, getLeads } from "@/lib/data";
import { LANGUAGE_LABELS, LEAD_STATUS_LABELS, TRANSFER_STATUS_LABELS, formatDateTime, formatRange, invitationDiffers, label } from "@/lib/format";

export interface LeadParams {
  search: string;
  status: string;
  page: number;
  lead?: string;
}

export async function LeadsSection({ params }: { params: LeadParams }) {
  const { search, status, page, lead } = params;
  const here = { tab: "customers", search, status, page: page > 1 ? page : undefined };

  let data;
  try {
    data = await getLeads({ search, status, page });
  } catch (error) {
    if (!(error instanceof BackendError)) throw error;
    return <ErrorMessage>The enquiries could not be loaded. {describeBackendError(error)}</ErrorMessage>;
  }

  return (
    <>
      {lead && <LeadPanel leadId={lead} closeHref={dashboardHref(here)} />}

      <form className="mb-4 flex flex-wrap items-end gap-2" role="search">
        <input type="hidden" name="tab" value="customers" />
        <label className="grid gap-1 text-sm font-medium text-slate-700">Search
          <Input name="search" defaultValue={search} placeholder="Name, email, phone or company" className="w-64" />
        </label>
        <label className="grid gap-1 text-sm font-medium text-slate-700">Status
          <Select name="status" defaultValue={status}>
            <option value="">All</option>
            {Object.entries(LEAD_STATUS_LABELS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </Select>
        </label>
        <Button type="submit">Filter</Button>
      </form>

      {data.items.length === 0 ? (
        <EmptyState title="No enquiries found" text={search || status ? "Try a different search or filter." : "Enquiries appear here after someone talks to the assistant and shares their details."} />
      ) : (
        <>
          <Table>
            <thead>
              <tr><Th>Customer</Th><Th>Email</Th><Th>Phone</Th><Th>Company</Th><Th>Interested in</Th><Th>Status</Th><Th>Follow-up</Th><Th>Created</Th><Th /></tr>
            </thead>
            <tbody>
              {data.items.map((item) => (
                <tr key={item.lead_id} className={item.lead_id === lead ? "bg-blue-50" : undefined}>
                  <Td className="font-medium">{item.customer_name}</Td>
                  <Td>{item.email ?? "-"}</Td>
                  <Td>
                    {item.phone ?? "-"}
                    {item.phone && <div className="mt-0.5"><StatusBadge status={item.phone_confirmed ? "confirmed" : "pending"} text={item.phone_confirmed ? "Confirmed" : "Not confirmed"} /></div>}
                  </Td>
                  <Td>{item.company_name ?? "-"}</Td>
                  <Td>{label(item.interested_service)}</Td>
                  <Td><StatusBadge status={item.status} text={LEAD_STATUS_LABELS[item.status]} /></Td>
                  <Td>{item.follow_up_required ? "Yes" : "No"}</Td>
                  <Td>{formatDateTime(item.created_at)}</Td>
                  <Td><Link className="font-medium text-brand underline" href={dashboardHref({ ...here, lead: item.lead_id })}>View details</Link></Td>
                </tr>
              ))}
            </tbody>
          </Table>
          <Pagination page={page} total={data.total} pageSize={PAGE_SIZE} hrefFor={(target) => dashboardHref({ ...here, page: target, lead })} />
        </>
      )}
    </>
  );
}

async function LeadPanel({ leadId, closeHref }: { leadId: string; closeHref: string }) {
  let lead;
  try {
    lead = (await getLead(leadId)).lead;
  } catch (error) {
    return (
      <div className="mb-4">
        <ErrorMessage>{error instanceof BackendError && error.status === 404 ? "That enquiry was not found." : "The enquiry could not be loaded."} <Link href={closeHref} className="underline">Close</Link></ErrorMessage>
      </div>
    );
  }

  const { appointment, latest_call: call } = lead;

  return (
    <section aria-label="Enquiry details" className="mb-6 rounded-xl border-2 border-brand/30 bg-white p-4 shadow-sm sm:p-5">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold">{lead.customer_name}</h2>
          <p className="text-sm text-slate-600">Enquiry received {formatDateTime(lead.created_at)}</p>
        </div>
        <div className="flex items-center gap-3">
          <StatusBadge status={lead.status} text={LEAD_STATUS_LABELS[lead.status]} />
          <Link href={closeHref} className="text-sm font-medium text-brand underline">Close</Link>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Customer">
          <DefinitionList items={[
            ["Email", lead.email],
            ["Phone", lead.phone ? `${lead.phone} (${lead.phone_confirmed ? "confirmed by the customer" : "not confirmed"})` : null],
            ["Company", lead.company_name],
            ["Preferred language", LANGUAGE_LABELS[lead.preferred_language ?? ""] ?? null],
          ]} />
        </Card>
        <Card title="Enquiry">
          <DefinitionList items={[
            ["Interested in", label(lead.interested_service)],
            ["Type", label(lead.enquiry_type)],
            ["Demo requested", lead.demo_requested ? "Yes" : "No"],
            ["Follow-up requested by customer", lead.follow_up_requested ? "Yes" : "No"],
          ]} />
          <p className="mt-3 text-xs font-medium uppercase tracking-wide text-slate-500">What the customer said</p>
          <p className="mt-0.5 whitespace-pre-wrap text-sm">{lead.enquiry_notes ?? "-"}</p>
        </Card>
        <Card title="Appointment">
          {appointment ? (
            <div className="grid gap-2 text-sm">
              <p>{formatRange(appointment.start_at, appointment.end_at, appointment.timezone)} ({appointment.timezone})</p>
              <p className="flex flex-wrap items-center gap-2">
                <StatusBadge status={appointment.status} />
                <span className="text-slate-500">Invitation:</span><StatusBadge status={appointment.customer_invitation_status} />
                <span className="text-slate-500">Team email:</span><StatusBadge status={appointment.team_notification_status} />
                {appointment.customer_email_status !== "disabled" && (
                  <><span className="text-slate-500">Customer email:</span><StatusBadge status={appointment.customer_email_status} /></>
                )}
              </p>
              {invitationDiffers(lead.email, appointment.invitation_email) && (
                <p className="text-xs text-amber-800">Customer email: {lead.email ?? "-"} / Invitation email: {appointment.invitation_email}</p>
              )}
              {appointment.meet_url && <a className="inline-flex items-center gap-1 font-medium text-brand underline" href={appointment.meet_url} target="_blank" rel="noopener noreferrer"><Video className="size-4" aria-hidden /> Open Google Meet</a>}
              <div className="mt-1 border-t border-slate-100 pt-2">
                <p className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-500">Meeting held</p>
                <MeetingControl appointmentId={appointment.appointment_id} meetingStatus={appointment.meeting_status} markedAt={appointment.meeting_marked_at} confirmed={appointment.status === "confirmed"} started={new Date(appointment.start_at) <= new Date()} />
              </div>
            </div>
          ) : <p className="text-sm text-slate-600">No appointment for this enquiry.</p>}
        </Card>
        <Card title="Latest call summary">
          {call ? (
            <div className="grid gap-2 text-sm">
              <p className="text-slate-500">{formatDateTime(call.started_at)} <StatusBadge status={call.status} /></p>
              {call.summary ? (
                <>
                  <p className="font-medium">{call.call_purpose}</p>
                  <p className="whitespace-pre-wrap">{call.summary}</p>
                  {call.key_points?.length ? <ul className="list-disc pl-5">{call.key_points.map((point) => <li key={point}>{point}</li>)}</ul> : null}
                </>
              ) : <p className="text-slate-600">No summary ({label(call.summary_status)}).</p>}
              {lead.human_transfer && (
                <p className="rounded-lg bg-slate-50 p-2 text-slate-800">
                  Asked for a team member on {lead.human_transfer.call_reference}: {lead.human_transfer.reason} ({TRANSFER_STATUS_LABELS[lead.human_transfer.status] ?? label(lead.human_transfer.status)}, {formatDateTime(lead.human_transfer.requested_at)}).
                  {lead.follow_up_requested ? " The customer asked to be followed up." : ""}
                </p>
              )}
            </div>
          ) : <p className="text-sm text-slate-600">No call is linked to this enquiry.</p>}
        </Card>
        <Card title="Status and employee notes" className="lg:col-span-2">
          <LeadEditor key={lead.lead_id} leadId={lead.lead_id} status={lead.status} notes={lead.employee_notes ?? ""} />
        </Card>
      </div>
    </section>
  );
}
