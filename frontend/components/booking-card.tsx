"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";
import { CalendarCheck, Copy, Video } from "lucide-react";

import { Button, Card, DefinitionList, LinkButton, StatusBadge } from "@/components/ui";
import { bookingSummaryText, invitationNote, prettyDate, serviceName, type BookingPayload } from "@/lib/contact";

/** The real result of the booking, sent to this browser by the assistant. */
export function BookingCard({ booking }: { booking: BookingPayload }) {
  const [copied, setCopied] = useState(false);
  const [linkCopied, setLinkCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(bookingSummaryText(booking));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2500);
    } catch {
      setCopied(false);
    }
  }

  async function copyLink() {
    if (!booking.meet_url) return;
    try {
      await navigator.clipboard.writeText(booking.meet_url);
      setLinkCopied(true);
      window.setTimeout(() => setLinkCopied(false), 2500);
    } catch {
      setLinkCopied(false);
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
          ["Invitation email", booking.invitation_email ?? "-"],
          ["Invitation", <StatusBadge key="inv" status={booking.customer_invitation_status} />],
          ...(booking.customer_email_status !== "disabled"
            ? ([["Confirmation email", <StatusBadge key="mail" status={booking.customer_email_status} />]] as [string, ReactNode][])
            : []),
          ["Team notification", <StatusBadge key="team" status={booking.team_notification_status} />],
          ...(booking.meet_url
            ? ([["Meeting link", <a key="link" className="break-all text-brand underline" href={booking.meet_url} target="_blank" rel="noopener noreferrer">{booking.meet_url}</a>]] as [string, ReactNode][])
            : []),
        ]}
      />
      {confirmed && (
        <p className={booking.customer_invitation_status === "sent" || booking.customer_invitation_status === "on_calendar" ? "mt-3 text-sm text-slate-700" : "mt-3 text-sm text-amber-800"}>
          {invitationNote(booking)}
        </p>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        {booking.meet_url && (
          <a className="inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-brand px-4 py-2 text-sm font-medium text-white hover:bg-brand-dark" href={booking.meet_url} target="_blank" rel="noopener noreferrer">
            <Video className="size-4" aria-hidden /> Open Google Meet
          </a>
        )}
        {booking.meet_url && (
          <Button variant="secondary" onClick={copyLink}><Copy className="size-4" aria-hidden /> {linkCopied ? "Copied" : "Copy meeting link"}</Button>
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
