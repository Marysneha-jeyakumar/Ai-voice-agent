import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  ACCEPTED_MESSAGE,
  POLL_MS,
  callerLabel,
  heartbeatMs,
  parsePresence,
  parseSnapshot,
  parseTransfer,
  presenceText,
  refusalText,
  requestIsGone,
  secondsLeft,
  shouldRun,
  withoutTransfer,
  type IncomingTransfer,
  type Presence,
} from "../lib/transfers.ts";

const presence = (extra: Partial<Presence> = {}): Presence => ({
  availability: "available",
  status: "available",
  last_seen_at: null,
  heartbeat_seconds: 10,
  expiry_seconds: 30,
  support_open: true,
  ...extra,
});

const transfer = (extra: Partial<IncomingTransfer> = {}): IncomingTransfer => ({
  transfer_id: "t1",
  status: "waiting",
  call_reference: "CALL-000032",
  caller_name: null,
  language: "en",
  interested_service: null,
  reason: "Custom pricing",
  handoff_summary: null,
  expires_at: "2026-11-24T10:01:00Z",
  seconds_remaining: 60,
  accepted_at: null,
  connect_deadline_at: null,
  ...extra,
});

test("the loops run only while the backend says available or busy (offline stops them)", () => {
  assert.equal(shouldRun(null), false);
  assert.equal(shouldRun(presence({ status: "offline", availability: "offline" })), false);
  assert.equal(shouldRun(presence({ status: "available" })), true);
  assert.equal(shouldRun(presence({ status: "busy" })), true);
  assert.equal(shouldRun(presence({ availability: "available", status: "offline" })), false); // a stale heartbeat
});

test("polling is every 3 seconds and the heartbeat follows the backend interval", () => {
  assert.equal(POLL_MS, 3000);
  assert.equal(heartbeatMs(presence({ heartbeat_seconds: 10 })), 10_000);
  assert.equal(heartbeatMs(null), 10_000);
  assert.equal(heartbeatMs(presence({ heartbeat_seconds: 0 })), 10_000); // a bad value never means a tight loop
});

test("the shown status is the backend's words", () => {
  assert.equal(presenceText(null), "Checking...");
  assert.equal(presenceText(presence({ status: "busy" })), "Busy");
  assert.equal(presenceText(presence()), "Available");
  assert.equal(presenceText(presence({ status: "offline" })), "Offline");
});

test("an unidentified caller is Anonymous, a linked customer keeps the saved name", () => {
  assert.equal(callerLabel(transfer()), "Anonymous");
  assert.equal(callerLabel(transfer({ caller_name: "  " })), "Anonymous");
  assert.equal(callerLabel(transfer({ caller_name: "Nimal Perera" })), "Nimal Perera");
});

test("the accepted message does not claim a connection", () => {
  assert.equal(ACCEPTED_MESSAGE, "Call accepted — awaiting human connection.");
  assert.doesNotMatch(ACCEPTED_MESSAGE, /connected to|you are connected/i);
});

test("requests taken, cancelled or expired are removed from the screen", () => {
  for (const code of ["already_assigned", "request_expired", "request_cancelled", "request_closed", "transfer_not_found"]) {
    assert.equal(requestIsGone(code), true, code);
  }
  for (const code of ["employee_busy", "employee_unavailable", undefined]) assert.equal(requestIsGone(code), false, String(code));
  assert.deepEqual(withoutTransfer([transfer({ transfer_id: "a" }), transfer({ transfer_id: "b" })], "a").map((t) => t.transfer_id), ["b"]);
});

test("refusals use clear wording, with the backend text as the fallback", () => {
  assert.equal(refusalText("already_assigned", "x"), "This call has already been accepted by another team member.");
  assert.equal(refusalText("request_expired", "x"), "This request has expired.");
  assert.equal(refusalText("something_else", "Backend words."), "Backend words.");
  assert.equal(refusalText(undefined, "Backend words."), "Backend words.");
});

test("the countdown never goes below zero and ignores bad dates", () => {
  const now = Date.parse("2026-11-24T10:00:30Z");
  assert.equal(secondsLeft("2026-11-24T10:01:00Z", now), 30);
  assert.equal(secondsLeft("2026-11-24T09:59:00Z", now), 0);
  assert.equal(secondsLeft(null, now), 0);
  assert.equal(secondsLeft("not a date", now), 0);
});

test("only well-formed backend answers are accepted", () => {
  assert.deepEqual(parseSnapshot({ presence: presence(), incoming: [transfer()], active: null })?.incoming.length, 1);
  assert.equal(parseSnapshot({ presence: presence(), incoming: [{ nope: 1 }], active: null }), null);
  assert.equal(parseSnapshot({ presence: { status: "weird" }, incoming: [], active: null }), null);
  assert.equal(parseSnapshot("garbage"), null);
  assert.ok(parsePresence({ presence: presence() }));
  assert.equal(parsePresence({ presence: null }), null);
  assert.ok(parseTransfer({ transfer: transfer() }));
  assert.equal(parseTransfer({}), null);
});

const text = (path: string) => readFileSync(path, "utf8");

test("every human-support server action checks the employee first and takes the id from the session", () => {
  const source = text("app/employee/actions.ts");
  for (const name of ["setAvailability", "sendHeartbeat", "pollTransfers", "acceptTransfer", "declineTransfer"]) {
    const start = source.indexOf(`export async function ${name}`);
    assert.ok(start >= 0, name);
    const body = source.slice(start, source.indexOf("\n}\n", start));
    assert.match(body, /await requireEmployee\(\);\s*\n\s*const employeeId = await sessionEmployeeId\(\);/, `${name} checks the role, then reads the session id`);
    assert.equal(/formData|employee_id: (?!employeeId)/.test(body), false, `${name} never uses a browser-supplied employee id`);
  }
  assert.match(source, /getSession\(\)\)\?\.user\?\.id/);
});

test("the browser never sees the key, the backend client or a LiveKit token, and adds no page", () => {
  const panel = text("components/employee/human-support.tsx");
  assert.match(panel, /^\s*"use client"/);
  for (const forbidden of ["AGENT_API_KEY", "process.env", "lib/backend", "lib/data", "lib/session", "livekit", "AccessToken", "/api/transfers", "/api/employees"]) {
    assert.equal(panel.includes(forbidden), false, forbidden);
  }
  const helpers = text("lib/transfers.ts");
  assert.equal(helpers.includes("import "), false, "the shared helpers import nothing");
});

test("the panel cleans up its timers and never runs two loops", () => {
  const panel = text("components/employee/human-support.tsx");

  assert.match(panel, /if \(!running\) return;/);
  assert.match(panel, /clearTimeout\(pollTimer\);\s*clearTimeout\(beatTimer\);/);
  assert.match(panel, /await pollTransfers\(\);[\s\S]*setTimeout\(poll, POLL_MS\)/, "the next poll is scheduled only after the previous finished");
  assert.equal(/setInterval\(.*poll|setInterval\(.*beat/.test(panel), false, "no overlapping interval for polling or the heartbeat");
  assert.match(panel, /clearInterval\(tick\)/);
});

test("the panel shows Available only from the backend's confirmation", () => {
  const panel = text("components/employee/human-support.tsx");
  const start = panel.indexOf("async function choose");
  const body = panel.slice(start, panel.indexOf("async function accept", start));

  assert.match(body, /if \(result\.ok && result\.presence\) \{\s*setPresence\(result\.presence\)/);
  assert.equal(/setPresence\(\{[^}]*status: "available"/.test(body), false, "never sets available itself");
});

test("the dashboard is still one page with its sections and now mounts the support panel", () => {
  const page = text("app/employee/page.tsx");
  for (const piece of ["HumanSupport", "LeadsSection", "AppointmentsSection", "CallsSection"]) assert.ok(page.includes(piece), piece);
});
