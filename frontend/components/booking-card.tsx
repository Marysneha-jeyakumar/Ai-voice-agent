"use client";

import Link from "next/link";
import { useState } from "react";
import { CalendarCheck, Copy, Video } from "lucide-react";

import { Button, Card, DefinitionList, LinkButton, StatusBadge } from "@/components/ui";
import { bookingSummaryText, prettyDate, serviceName, type BookingPayload } from "@/lib/contact";

/** The real result of the booking, sent to this browser by the assistant. */
export function BookingCard({ booking }: { booking: BookingPayload }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(bookingSummaryText(booking));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2500);
    } catch {
      setCopied(false);
    }
  }

  const confirmed = booking.booking_status === "confirmed";

  return (
    <Card>
      <h2 className="mb-3 flex items-center gap-2 text-base font-semibold text-slate-900">
        <CalendarCheck className="size-5 text-accent" aria-hidden /> Your demonstration
      </h2>
      <DefinitionList
        items={[
          ["Reference", <code key="ref" className="break-all text-xs">{booking.appointment_id}</code>],
          ["Date", prettyDate(booking.appointment_date)],
          ["Time", `${booking.start_time} to ${booking.end_time} (${booking.timezone})`],
          ["Service", serviceName(booking.interested_service)],
          ["Booking status", <StatusBadge key="status" status={booking.booking_status} />],
          ["Invitation sent to", booking.invitation_email],
          ["Invitation", <StatusBadge key="inv" status={booking.customer_invitation_status} />],
          ["Team notification", <StatusBadge key="team" status={booking.team_notification_status} />],
        ]}
      />
      {confirmed && booking.customer_invitation_status !== "sent" && (
        <p className="mt-3 text-sm text-amber-800">Your demonstration is booked, but the invitation email has not been sent. Use the Meet link below and keep this reference.</p>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        {booking.meet_url && (
          <a className="inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-brand px-4 py-2 text-sm font-medium text-white hover:bg-brand-dark" href={booking.meet_url} target="_blank" rel="noopener noreferrer">
            <Video className="size-4" aria-hidden /> Open Google Meet
          </a>
        )}
        <Button variant="secondary" onClick={copy}><Copy className="size-4" aria-hidden /> {copied ? "Copied" : "Copy appointment details"}</Button>
        {booking.signed_in && <LinkButton href="/customer/appointments" variant="secondary">My Appointments</LinkButton>}
      </div>
      {!booking.signed_in && (
        <p className="mt-3 text-xs text-slate-500">Keep this reference. <Link href="/login?role=customer" className="underline">Log in</Link> before your next call to see your bookings in My Appointments.</p>
      )}
    </Card>
  );
}
