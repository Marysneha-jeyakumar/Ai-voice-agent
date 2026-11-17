import assert from "node:assert/strict";
import { test } from "node:test";

import { createLimiter, positiveInt } from "../lib/rate-limit.ts";

test("calls over the limit are refused until the window passes", () => {
  let now = 1_000_000;
  const limiter = createLimiter(2, 60_000, () => now);

  assert.equal(limiter.check("guest").ok, true);
  assert.equal(limiter.check("guest").ok, true);
  const refused = limiter.check("guest");
  assert.equal(refused.ok, false);
  assert.equal(refused.retryAfterSeconds, 60);

  now += 59_000;
  assert.equal(limiter.check("guest").ok, false);
  now += 2_000;
  assert.equal(limiter.check("guest").ok, true);
});

test("each visitor has their own count", () => {
  const limiter = createLimiter(1, 1000, () => 5);
  assert.equal(limiter.check("a").ok, true);
  assert.equal(limiter.check("b").ok, true);
  assert.equal(limiter.check("a").ok, false);
});

test("refused attempts do not extend the wait", () => {
  let now = 0;
  const limiter = createLimiter(1, 10_000, () => now);
  limiter.check("a");
  for (let i = 0; i < 5; i++) { now += 1000; limiter.check("a"); }
  now = 10_001;
  assert.equal(limiter.check("a").ok, true);
});

test("settings fall back safely", () => {
  assert.equal(positiveInt("600", 1), 600);
  assert.equal(positiveInt("abc", 7), 7);
  assert.equal(positiveInt("-5", 7), 7);
  assert.equal(positiveInt(undefined, 7), 7);
});
