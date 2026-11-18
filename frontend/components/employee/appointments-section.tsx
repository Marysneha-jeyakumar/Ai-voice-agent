import { Video } from "lucide-react";

import { dashboardHref } from "@/components/employee/tabs";
import { MeetingControl } from "@/components/meeting-control";
import { RetryButton } from "@/components/retry-button";
import { Button, EmptyState, ErrorMessage, Pagination, Select, StatusBadge, Table, Td, Th } from "@/components/ui";
import { BackendError, describeBackendError } from "@/lib/backend";
import { PAGE_SIZE, getAppointments } from "@/lib/data";
import { formatRange, invitationDiffers, label } from "@/lib/format";

export async function AppointmentsSection({ params }: { params: { status: string; page: number } }) {
  const { status, page } = params;

  let data;
  try {
    data = await getAppointments({ status, page });
  } catch (error) {
    if (!(error instanceof BackendError)) throw error;
    return <ErrorMessage>The appointments could not be loaded. {describeBackendError(error)}</ErrorMessage>;
  }

  return (
    <>
      <form className="mb-4 flex flex-wrap items-end gap-2">
        <input type="hidden" name="tab" value="appointments" />
        <label className="grid gap-1 text-sm font-medium text-slate-700">Booking status
          <Select name="status" defaultValue={status}>
            <option value="">All</option><option value="confirmed">Confirmed</option><option value="pending">Pending</option><option value="failed">Failed</option>
          </Select>
        </label>
        <Button type="submit">Filter</Button>
      </form>

      {data.items.length === 0 ? (
        <EmptyState title="No appointments" text="Booked demonstrations appear here." />
      ) : (
        <>
          <Table>
            <thead>
              <tr><Th>Customer</Th><Th>When (Asia/Colombo)</Th><Th>Interested in</Th><Th>Booking</Th><Th>Meeting</Th><Th>Customer invitation</Th><Th>Team email</Th><Th>Meeting held</Th></tr>
            </thead>
            <tbody>
              {data.items.map((item) => (
                <tr key={item.appointment_id}>
                  <Td><span className="font-medium">{item.customer_name}</span><div className="text-xs text-slate-500">{item.email ?? ""}</div>{invitationDiffers(item.email, item.invitation_email) && <div className="mt-0.5 text-xs text-amber-800">Invitation sent to: {item.invitation_email}</div>}</Td>
                  <Td>{formatRange(item.start_at, item.end_at, item.timezone)}</Td>
                  <Td>{label(item.interested_service)}</Td>
                  <Td><StatusBadge status={item.status} /></Td>
                  <Td>
                    {item.meet_url ? (
                      <a className="inline-flex items-center gap-1 font-medium text-brand underline" href={item.meet_url} target="_blank" rel="noopener noreferrer"><Video className="size-4" aria-hidden /> Open</a>
                    ) : "-"}
                  </Td>
                  <Td>
                    <StatusBadge status={item.customer_invitation_status} />
                    {item.customer_email_status !== "disabled" && (
                      <div className="mt-1 text-xs text-slate-500">Email: <StatusBadge status={item.customer_email_status} /></div>
                    )}
                  </Td>
                  <Td>
                    <div className="grid gap-2">
                      <StatusBadge status={item.team_notification_status} />
                      {item.status === "confirmed" && item.team_notification_status !== "sent" && <RetryButton appointmentId={item.appointment_id} />}
                    </div>
                  </Td>
                  <Td>
                    <MeetingControl appointmentId={item.appointment_id} meetingStatus={item.meeting_status} markedAt={item.meeting_marked_at} confirmed={item.status === "confirmed"} started={new Date(item.start_at) <= new Date()} />
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
          <Pagination page={page} total={data.total} pageSize={PAGE_SIZE} hrefFor={(target) => dashboardHref({ tab: "appointments", status, page: target })} />
        </>
      )}
      <p className="mt-3 text-xs text-slate-500">&quot;Sent&quot; means the email service accepted the message. A failed customer invitation needs a manual check in Google Calendar.</p>
    </>
  );
}
