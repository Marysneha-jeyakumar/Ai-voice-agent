import assert from "node:assert/strict";
import { test } from "node:test";

import {
  CALL_OUTCOME_LABELS,
  CALL_STATUS_LABELS,
  callDateRange,
  callTitle,
  callerName,
  formatDateTime,
  formatDuration,
  formatRange,
  invitationDiffers,
  label,
} from "../lib/format.ts";

test("times are shown in Asia/Colombo", () => {
  assert.match(formatDateTime("2026-11-23T08:30:00Z"), /23 Nov 2026/);
  assert.match(formatDateTime("2026-11-23T08:30:00Z"), /14:00/);
  assert.match(formatRange("2026-11-23T08:30:00Z", "2026-11-23T09:00:00Z"), /14:00 to 14:30/);
});

test("a date near midnight UTC moves to the next day in Sri Lanka", () => {
  assert.match(formatDateTime("2026-11-22T20:00:00Z"), /23 Nov 2026/);
});

test("missing or broken values are shown as a dash", () => {
  assert.equal(formatDateTime(null), "-");
  assert.equal(formatDateTime("not a date"), "-");
  assert.equal(formatDuration(null), "-");
  assert.equal(label(null), "-");
});

test("durations and labels are readable", () => {
  assert.equal(formatDuration(95), "1m 35s");
  assert.equal(formatDuration(42), "42s");
  assert.equal(label("demo_requested"), "Demo requested");
});

test("the invitation address is shown only when it differs from the customer record's email", () => {
  assert.equal(invitationDiffers("a@example.com", "a@example.com"), false);
  assert.equal(invitationDiffers("A@Example.com ", "a@example.com"), false); // case and spaces do not count
  assert.equal(invitationDiffers("old@example.com", "new@example.com"), true);
  assert.equal(invitationDiffers(null, "new@example.com"), true);
  assert.equal(invitationDiffers("a@example.com", null), false);
});

const noOne = { call_reference: "CALL-000001", customer_name: null, account_name: null, account_email: null };

test("an unidentified caller is shown as Anonymous with the call reference, never an invented name", () => {
  assert.equal(callerName(noOne), "Anonymous");
  assert.equal(callTitle(noOne), "Anonymous - CALL-000001");
});

test("a known customer, or else the signed-in account, is named; no profile is claimed", () => {
  assert.equal(callerName({ ...noOne, customer_name: "Nimal Perera", account_name: "N P" }), "Nimal Perera");
  assert.equal(callerName({ ...noOne, account_name: "Maya Silva" }), "Maya Silva");
  assert.equal(callerName({ ...noOne, account_email: "maya@example.com" }), "maya@example.com");
});

test("every call status and outcome the backend can send has a readable label", () => {
  for (const status of ["connecting", "in_progress", "completed", "disconnected", "failed"]) assert.ok(CALL_STATUS_LABELS[status], status);
  for (const outcome of ["no_conversation", "general_enquiry", "service_interest", "demo_requested", "demo_booked", "follow_up_required", "no_action", "unknown"]) {
    assert.ok(CALL_OUTCOME_LABELS[outcome], outcome);
  }
});

test("a date range becomes inclusive Sri Lanka times, and bad dates are ignored", () => {
  assert.deepEqual(callDateRange("2026-11-01", "2026-11-30"), {
    started_from: "2026-11-01T00:00:00+05:30",
    started_to: "2026-11-30T23:59:59+05:30",
  });
  assert.deepEqual(callDateRange("11/01/2026", undefined), {});
  assert.deepEqual(callDateRange("2026-11-01; DROP", "x"), {});
});
