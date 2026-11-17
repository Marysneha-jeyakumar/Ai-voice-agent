import { Video } from "lucide-react";

import { EmptyState, ErrorMessage, PageHeader, StatusBadge, Table, Td, Th } from "@/components/ui";
import { BackendError } from "@/lib/backend";
import { getMyAppointments } from "@/lib/data";
import { formatDate, formatTimeRange, label } from "@/lib/format";

export const metadata = { title: "My Appointments" };

export default async function MyAppointments() {
  let items;
  try {
    items = (await getMyAppointments()).items;
  } catch (error) {
    if (!(error instanceof BackendError)) throw error;
    return (
      <>
        <PageHeader title="My Appointments" />
        <ErrorMessage>Your appointments could not be loaded right now. Please try again shortly.</ErrorMessage>
      </>
    );
  }

  return (
    <>
      <PageHeader title="My Appointments" text="Demonstrations booked during conversations you had while signed in. Times are in Sri Lanka time." />
      {items.length === 0 ? (
        <EmptyState title="No appointments yet" text="Start a conversation on your Dashboard and book a demonstration. Bookings made as a guest are not shown here." />
      ) : (
        <Table>
          <thead><tr><Th>Date</Th><Th>Time</Th><Th>Interested in</Th><Th>Status</Th><Th>Meeting</Th></tr></thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.appointment_id}>
                <Td>{formatDate(item.start_at, item.timezone)}</Td>
                <Td>{formatTimeRange(item.start_at, item.end_at, item.timezone)}</Td>
                <Td>{label(item.interested_service)}</Td>
                <Td><StatusBadge status={item.status} /></Td>
                <Td>
                  {item.meet_url ? (
                    <a className="inline-flex items-center gap-1 font-medium text-brand underline" href={item.meet_url} target="_blank" rel="noopener noreferrer"><Video className="size-4" aria-hidden /> Open Google Meet</a>
                  ) : "-"}
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </>
  );
}
