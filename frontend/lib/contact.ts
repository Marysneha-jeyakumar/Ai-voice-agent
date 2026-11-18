// Pure helpers for the on-screen contact confirmation and the booking card. No imports, so they
// can be tested on their own. The browser only does quick checks: the agent asks the backend to
// validate and normalise everything again before anything is kept.

export interface ShowPayload {
  confirmation_id: string;
  prefill: { full_name: string; email: string; phone: string; company_name: string };
  /** The signed-in customer's account email, or null for a guest. */
  account_email: string | null;
  /** The email the customer said differs from their account email. */
  email_differs: boolean;
}

export type EmailChoice = "account" | "other";

export interface FormValues {
  full_name: string;
  email: string;
  phone: string;
  company_name: string;
  email_choice: EmailChoice;
  details_correct: boolean;
}

export type FormField = "full_name" | "email" | "phone" | "details_correct" | "form";
export type FormErrors = Partial<Record<FormField, string>>;

const text = (value: unknown): string => (typeof value === "string" ? value : "");

/** The request the agent sent, or null if it is not shaped like one (it is then ignored). */
export function parseShowPayload(raw: string): ShowPayload | null {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof data !== "object" || data === null) return null;
  const body = data as Record<string, unknown>;
  const prefill = body.prefill as Record<string, unknown> | undefined;
  if (typeof body.confirmation_id !== "string" || !body.confirmation_id || typeof prefill !== "object" || prefill === null) return null;

  return {
    confirmation_id: body.confirmation_id,
    prefill: {
      full_name: text(prefill.full_name),
      email: text(prefill.email),
      phone: text(prefill.phone),
      company_name: text(prefill.company_name),
    },
    account_email: typeof body.account_email === "string" && body.account_email ? body.account_email : null,
    email_differs: body.email_differs === true,
  };
}

export function initialChoice(request: ShowPayload): EmailChoice {
  return request.account_email && !request.email_differs ? "account" : "other";
}

const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

/** Quick checks before sending. The real validation (and the E.164 phone format) is the backend's. */
export function validateForm(values: FormValues, accountEmail: string | null): FormErrors {
  const errors: FormErrors = {};
  if (values.full_name.trim().length < 2) errors.full_name = "Enter your full name.";

  const usingAccount = values.email_choice === "account" && accountEmail !== null;
  if (!usingAccount && !EMAIL_SHAPE.test(values.email.trim())) errors.email = "Enter a valid email address.";

  const phone = values.phone.trim();
  if (phone && (!/^[+\d][\d\s().-]{5,}$/.test(phone) || phone.replace(/\D/g, "").length < 7)) {
    errors.phone = "Enter a valid phone number, for example 077 123 4567 or +44 20 7946 0958.";
  }
  if (!values.details_correct) errors.details_correct = "Tick the box to confirm your details are correct.";
  return errors;
}

export function confirmPayload(confirmationId: string, values: FormValues, accountEmail: string | null) {
  const usingAccount = values.email_choice === "account" && accountEmail !== null;
  return {
    action: "confirm" as const,
    confirmation_id: confirmationId,
    details_correct: values.details_correct,
    email_choice: usingAccount ? "account" : "other",
    full_name: values.full_name.trim(),
    email: usingAccount ? "" : values.email.trim(),
    phone: values.phone.trim(),
    company_name: values.company_name.trim(),
  };
}

/** What the agent answered: success, or messages to show next to the fields. */
export function parseSubmitReply(raw: string): { ok: boolean; errors: FormErrors } {
  try {
    const data = JSON.parse(raw) as { ok?: unknown; errors?: Record<string, unknown>; error?: unknown };
    if (data.ok === true) return { ok: true, errors: {} };
    const errors: FormErrors = {};
    for (const [field, message] of Object.entries(data.errors ?? {})) {
      if (typeof message === "string") errors[(["full_name", "email", "phone", "details_correct"].includes(field) ? field : "form") as FormField] = message;
    }
    if (Object.keys(errors).length === 0) {
      errors.form = data.error === "stale" ? "This card is out of date. Please ask the assistant to show it again." : "The details could not be confirmed. Please try again.";
    }
    return { ok: false, errors };
  } catch {
    return { ok: false, errors: { form: "The details could not be confirmed. Please try again." } };
  }
}

// ---- the booking card ---------------------------------------------------------------------------------

export interface BookingPayload {
  appointment_id: string;
  booking_status: string;
  appointment_date: string;
  start_time: string;
  end_time: string;
  timezone: string;
  interested_service: string | null;
  invitation_email: string | null;
  meet_url: string | null;
  customer_invitation_status: string;
  team_notification_status: string;
  /** Direct confirmation email: "disabled" until a verified sending domain is set up. */
  customer_email_status: string;
  signed_in: boolean;
}

export function parseBookingPayload(raw: string): BookingPayload | null {
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof data !== "object" || data === null) return null;
  const body = data as Record<string, unknown>;
  for (const key of ["appointment_id", "booking_status", "appointment_date", "start_time", "end_time", "timezone"]) {
    if (typeof body[key] !== "string" || !body[key]) return null;
  }
  const meet = typeof body.meet_url === "string" && body.meet_url.startsWith("https://") ? body.meet_url : null;

  return {
    appointment_id: body.appointment_id as string,
    booking_status: body.booking_status as string,
    appointment_date: body.appointment_date as string,
    start_time: body.start_time as string,
    end_time: body.end_time as string,
    timezone: body.timezone as string,
    interested_service: typeof body.interested_service === "string" ? body.interested_service : null,
    invitation_email: typeof body.invitation_email === "string" ? body.invitation_email : null,
    meet_url: meet,
    customer_invitation_status: text(body.customer_invitation_status) || "pending",
    team_notification_status: text(body.team_notification_status) || "pending",
    customer_email_status: text(body.customer_email_status) || "disabled",
    signed_in: body.signed_in === true,
  };
}

export function serviceName(value: string | null): string {
  return value ? value.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) : "Not specified";
}

export function prettyDate(isoDate: string): string {
  const date = new Date(`${isoDate}T00:00:00Z`);
  return Number.isNaN(date.getTime())
    ? isoDate
    : new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "long", day: "numeric", month: "long", year: "numeric" }).format(date);
}

/**
 * What the customer may be told about the invitation. "sent" means Google Calendar accepted the
 * invitation request, never that it reached an inbox; "on_calendar" means the customer is the
 * calendar owner, so Google sends no separate email.
 */
export function invitationNote(b: BookingPayload): string {
  const to = b.invitation_email ?? "your email address";
  switch (b.customer_invitation_status) {
    case "sent":
      return `Google Calendar was asked to send the invitation to ${to}. If it does not arrive, check your Spam folder and use the Meet link below.`;
    case "on_calendar":
      return "This meeting is on your Google Calendar. No separate email is sent for it. Use the Meet link below.";
    default:
      return "Your demonstration is booked, but the invitation has not been sent. Use the Meet link below and keep this reference.";
  }
}

/** Plain text for the Copy button. */
export function bookingSummaryText(b: BookingPayload): string {
  return [
    "TaskForce AI - Product Demonstration",
    `Reference: ${b.appointment_id}`,
    `Date: ${prettyDate(b.appointment_date)}`,
    `Time: ${b.start_time} to ${b.end_time} (${b.timezone})`,
    `Service: ${serviceName(b.interested_service)}`,
    `Status: ${b.booking_status}`,
    `Invitation email: ${b.invitation_email ?? "-"}`,
    `Google Meet: ${b.meet_url ?? "-"}`,
  ].join("\n");
}
