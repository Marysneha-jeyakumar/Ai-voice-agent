import assert from "node:assert/strict";
import { test } from "node:test";

import { formatDateTime, formatDuration, formatRange, label } from "../lib/format.ts";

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
