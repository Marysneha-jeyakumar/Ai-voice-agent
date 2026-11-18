import assert from "node:assert/strict";
import { test } from "node:test";

import {
  bookingSummaryText,
  confirmPayload,
  initialChoice,
  invitationNote,
  parseBookingPayload,
  parseShowPayload,
  parseSubmitReply,
  prettyDate,
  validateForm,
  type FormValues,
} from "../lib/contact.ts";

const show = (extra: object = {}) =>
  JSON.stringify({
    confirmation_id: "c1",
    prefill: { full_name: "John Smith", email: "john@example.com", phone: "077 123 4567", company_name: "" },
    account_email: null,
    email_differs: false,
    ...extra,
  });

const values = (extra: Partial<FormValues> = {}): FormValues => ({
  full_name: "John Smith",
  email: "john@example.com",
  phone: "077 123 4567",
  company_name: "",
  email_choice: "other",
  details_correct: true,
  ...extra,
});

test("a request from the assistant is read, and anything else is ignored", () => {
  const request = parseShowPayload(show());

  assert.equal(request?.confirmation_id, "c1");
  assert.equal(request?.prefill.email, "john@example.com");
  assert.equal(request?.account_email, null);
  for (const bad of ["", "not json", "null", "[]", JSON.stringify({ prefill: {} }), JSON.stringify({ confirmation_id: "", prefill: {} }), JSON.stringify({ confirmation_id: "x" })]) {
    assert.equal(parseShowPayload(bad), null, bad);
  }
});

test("missing prefill fields become empty text, never undefined", () => {
  const request = parseShowPayload(JSON.stringify({ confirmation_id: "c1", prefill: { full_name: "A B" } }));

  assert.deepEqual(request?.prefill, { full_name: "A B", email: "", phone: "", company_name: "" });
});

test("a signed-in customer starts on their account email unless it differs from what was said", () => {
  const same = parseShowPayload(show({ account_email: "john.smith@gmail.com" }))!;
  const differs = parseShowPayload(show({ account_email: "john.smith@gmail.com", email_differs: true }))!;

  assert.equal(initialChoice(same), "account");
  assert.equal(initialChoice(differs), "other");  // never silently picks one when they differ
  assert.equal(initialChoice(parseShowPayload(show())!), "other");
});

test("good details pass and nothing is invented", () => {
  assert.deepEqual(validateForm(values(), null), {});
  assert.deepEqual(validateForm(values({ phone: "" }), null), {});  // the phone may be left empty
});

test("bad details are explained", () => {
  assert.ok(validateForm(values({ full_name: "J" }), null).full_name);
  for (const email of ["", "john", "john@", "john@example", "a b@c.com"]) assert.ok(validateForm(values({ email }), null).email, email);
  for (const phone of ["abc", "12", "++", "0771"]) assert.ok(validateForm(values({ phone }), null).phone, phone);
  assert.ok(validateForm(values({ details_correct: false }), null).details_correct);
});

test("an account email needs no typed address, another one does", () => {
  assert.deepEqual(validateForm(values({ email: "", email_choice: "account" }), "me@gmail.com"), {});
  assert.ok(validateForm(values({ email: "", email_choice: "other" }), "me@gmail.com").email);
  // "account" with no account (a guest) is treated as typing an address
  assert.ok(validateForm(values({ email: "", email_choice: "account" }), null).email);
});

test("the answer sent to the assistant carries the choice, trimmed, and no typed email for the account address", () => {
  const account = confirmPayload("c1", values({ email: "ignored@x.com", email_choice: "account", full_name: "  John Smith " }), "me@gmail.com");
  const other = confirmPayload("c1", values({ email: " john@company.com " }), "me@gmail.com");
  const guest = confirmPayload("c1", values({ email_choice: "account" }), null);

  assert.deepEqual([account.email_choice, account.email, account.full_name], ["account", "", "John Smith"]);
  assert.deepEqual([other.email_choice, other.email], ["other", "john@company.com"]);
  assert.deepEqual([guest.email_choice, guest.email], ["other", "john@example.com"]);
  assert.equal(account.action, "confirm");
  assert.equal(account.confirmation_id, "c1");
});

test("the assistant's reply is understood", () => {
  assert.deepEqual(parseSubmitReply(JSON.stringify({ ok: true, status: "confirmed" })), { ok: true, errors: {} });
  assert.deepEqual(parseSubmitReply(JSON.stringify({ ok: false, errors: { email: "Enter a valid email address.", phone: "Bad", weird: "x" } })).errors, {
    email: "Enter a valid email address.",
    phone: "Bad",
    form: "x",
  });
  assert.match(parseSubmitReply(JSON.stringify({ ok: false, error: "stale" })).errors.form!, /out of date/);
  assert.equal(parseSubmitReply("garbage").ok, false);
  assert.ok(parseSubmitReply("garbage").errors.form);
});

const booking = (extra: object = {}) =>
  JSON.stringify({
    appointment_id: "3f2b8c1e-0c52-4b7e-9a57-3a1d2f6b9c10",
    booking_status: "confirmed",
    appointment_date: "2026-11-17",
    start_time: "14:00",
    end_time: "14:30",
    timezone: "Asia/Colombo",
    interested_service: "ai_voice_agents",
    invitation_email: "john@company.com",
    meet_url: "https://meet.google.com/aaa-bbbb-ccc",
    customer_invitation_status: "sent",
    team_notification_status: "failed",
    signed_in: true,
    ...extra,
  });

test("the booking card shows what the backend reported, including a failed team email", () => {
  const card = parseBookingPayload(booking())!;

  assert.equal(card.booking_status, "confirmed");
  assert.equal(card.team_notification_status, "failed");
  assert.equal(card.invitation_email, "john@company.com");
  assert.equal(card.meet_url, "https://meet.google.com/aaa-bbbb-ccc");
  assert.equal(card.signed_in, true);
});

test("the invitation note never claims inbox delivery or a separate email for the calendar owner", () => {
  const sent = invitationNote(parseBookingPayload(booking())!);
  assert.ok(sent.includes("john@company.com") && sent.includes("Spam"));
  assert.ok(!/was sent|has been sent|arrived/.test(sent));

  const owner = invitationNote(parseBookingPayload(booking({ customer_invitation_status: "on_calendar" }))!);
  assert.ok(owner.includes("Google Calendar") && owner.includes("No separate email"));

  const failed = invitationNote(parseBookingPayload(booking({ customer_invitation_status: "failed" }))!);
  assert.ok(failed.includes("has not been sent") && failed.includes("Meet link"));
});

test("the confirmation email status defaults to disabled and is passed through", () => {
  assert.equal(parseBookingPayload(booking())!.customer_email_status, "disabled");
  assert.equal(parseBookingPayload(booking({ customer_email_status: "sent" }))!.customer_email_status, "sent");
});

test("a booking message without the essentials, or with an unsafe link, is not trusted", () => {
  for (const key of ["appointment_id", "booking_status", "appointment_date", "start_time", "end_time", "timezone"]) {
    assert.equal(parseBookingPayload(booking({ [key]: "" })), null, key);
  }
  assert.equal(parseBookingPayload("nope"), null);
  assert.equal(parseBookingPayload(booking({ meet_url: "javascript:alert(1)" }))!.meet_url, null);
  assert.equal(parseBookingPayload(booking({ meet_url: "http://insecure.example" }))!.meet_url, null);
});

test("the copied text has every detail", () => {
  const text = bookingSummaryText(parseBookingPayload(booking())!);

  for (const part of ["3f2b8c1e-0c52-4b7e-9a57-3a1d2f6b9c10", "Tuesday, 17 November 2026", "14:00 to 14:30 (Asia/Colombo)", "Ai voice agents", "confirmed", "john@company.com", "https://meet.google.com/aaa-bbbb-ccc"]) {
    assert.ok(text.includes(part), part);
  }
  assert.equal(prettyDate("not a date"), "not a date");
});
