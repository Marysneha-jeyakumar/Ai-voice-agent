import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { HANDLING_LABELS, RESOLUTION_LABELS, TRANSFER_STATUS_LABELS, durationText, handlingText } from "../lib/format.ts";

const text = (path: string) => readFileSync(path, "utf8");

test("only a real human connection is labelled AI + Human; a failed request is AI only with a note", () => {
  assert.equal(handlingText("ai_human", true), "AI + Human");
  assert.equal(handlingText("ai_only", false), "AI only");
  assert.equal(handlingText("ai_only", true), "AI only (human requested)");
  assert.equal(HANDLING_LABELS.ai_human, "AI + Human");
});

test("a duration that could not be worked out reads Not available, never a guess or a negative", () => {
  assert.equal(durationText(null), "Not available");
  assert.equal(durationText(undefined), "Not available");
  assert.equal(durationText(-5), "Not available");
  assert.equal(durationText(395), "6m 35s");
  assert.equal(durationText(0), "0s");
});

test("every transfer status and resolution value has a readable label", () => {
  for (const status of ["waiting", "accepted", "connecting", "connected", "completed", "cancelled", "timed_out", "failed", "unavailable"]) {
    assert.ok(TRANSFER_STATUS_LABELS[status], status);
  }
  assert.deepEqual(Object.keys(RESOLUTION_LABELS), ["resolved", "follow_up_required", "unresolved"]);
});

test("the notes action checks the employee role, uses the session id and never a browser-supplied employee", () => {
  const source = text("app/employee/actions.ts");
  const start = source.indexOf("export async function saveResolution");
  const body = source.slice(start, source.indexOf("\n}\n", start));

  assert.match(body, /await requireEmployee\(\);\s*\n\s*const employeeId = await sessionEmployeeId\(\);/);
  assert.equal(/formData\.get\("employee_id"\)/.test(body), false);
  assert.match(body, /employee_id: employeeId/);
  assert.match(body, /"PUT", `\/api\/transfers\/\$\{transferId\}\/resolution`/);
});

test("the notes form is offered only to the employee who took the call, and ending a call never needs it", () => {
  const section = text("components/employee/calls-section.tsx");

  assert.match(section, /connected\.assigned_employee_id === me/);
  assert.match(section, /await requireEmployee\(\)\)\.user\.id/); // the viewer comes from the server session
  assert.ok(section.includes("Notes are optional."));
  assert.equal(text("components/employee/human-call.tsx").includes("saveResolution"), false, "ending the call does not depend on notes");
  assert.match(text("components/employee/resolution-form.tsx"), /^\s*"use client"/);
});

test("call history shows a small cleanup note and never infrastructure detail or the raw error", () => {
  const section = text("components/employee/calls-section.tsx");

  assert.ok(section.includes("attempt.cleanup_notice"));
  for (const hidden of ["cleanup_error", "cleanup_remaining", "cleanup_attempts", "LIVEKIT", "access_token"]) {
    assert.equal(section.includes(hidden), false, hidden);
  }
  const types = text("lib/backend.ts");
  assert.equal(types.includes("cleanup_error"), false);
});

test("the timeline text explains the overlap and does not claim an exact assistant duration", () => {
  const section = text("components/employee/calls-section.tsx");

  assert.ok(section.includes("overlaps the assistant&apos;s conversation and is not added to it"));
  assert.ok(section.includes("The exact moment the assistant left is not recorded."));
  assert.equal(/AI conversation duration/i.test(section), false);
});

test("the Call History section stays inside the one dashboard, with its existing filters and pagination", () => {
  const section = text("components/employee/calls-section.tsx");

  for (const piece of ["Pagination", "getCalls", 'name="search"', 'name="caller_type"', 'name="follow_up"', "<Th>Handling</Th>"]) assert.ok(section.includes(piece), piece);
  assert.ok(text("app/employee/page.tsx").includes("CallsSection"));
});
