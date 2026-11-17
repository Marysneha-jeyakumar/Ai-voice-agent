import assert from "node:assert/strict";
import { test } from "node:test";

import { RING_BURSTS, RING_PERIOD_SECONDS, WAIT_LIMIT_SECONDS, assistantJoined, createRingtone, shouldRing, waitExpired } from "../lib/ringtone.ts";

test("the assistant counts as joined once it reports an active state", () => {
  for (const state of ["idle", "listening", "thinking", "speaking"]) assert.equal(assistantJoined(state), true, state);
  for (const state of ["disconnected", "connecting", "pre-connect-buffering", "initializing", "failed", ""]) assert.equal(assistantJoined(state), false, state);
});

test("the phone rings while waiting, and stops the moment the assistant is there", () => {
  assert.equal(shouldRing({ agentState: "connecting", enabled: true, waitedSeconds: 3 }), true);
  assert.equal(shouldRing({ agentState: "initializing", enabled: true, waitedSeconds: 8 }), true);
  assert.equal(shouldRing({ agentState: "listening", enabled: true, waitedSeconds: 8 }), false);
  assert.equal(shouldRing({ agentState: "speaking", enabled: true, waitedSeconds: 8 }), false);
});

test("the caller can switch the ringtone off, and it never rings past the wait limit", () => {
  assert.equal(shouldRing({ agentState: "connecting", enabled: false, waitedSeconds: 1 }), false);
  assert.equal(shouldRing({ agentState: "connecting", enabled: true, waitedSeconds: WAIT_LIMIT_SECONDS }), false);
});

test("the call gives up after 25 seconds without an assistant, but never while it is there", () => {
  assert.equal(WAIT_LIMIT_SECONDS, 25);
  assert.equal(waitExpired("connecting", 24), false);
  assert.equal(waitExpired("connecting", 25), true);
  assert.equal(waitExpired("disconnected", 60), true);
  assert.equal(waitExpired("listening", 60), false); // a long conversation is not a timeout
});

test("the ring is two short bursts inside a repeating 3 second pattern", () => {
  assert.equal(RING_BURSTS.length, 2);
  assert.equal(RING_PERIOD_SECONDS, 3);
  for (const burst of RING_BURSTS) assert.ok(burst.start + burst.duration < RING_PERIOD_SECONDS);
});

// ---- the sound itself, with a pretend audio system ------------------------------------------------

class FakeParam {
  setValueAtTime() {}
  linearRampToValueAtTime() {}
}

function install() {
  const log = { contexts: 0, oscillators: [] as number[], closed: 0, started: 0 };
  class FakeAudioContext {
    currentTime = 0;
    destination = {};
    constructor() {
      log.contexts++;
    }
    async resume() {}
    async close() {
      log.closed++;
    }
    createGain() {
      return { gain: new FakeParam(), connect() {} };
    }
    createOscillator() {
      const tone = {
        frequency: { value: 0 },
        connect() {},
        start() {
          log.started++;
        },
        stop() {},
      };
      log.oscillators.push(0);
      return tone;
    }
  }
  (globalThis as { AudioContext?: unknown }).AudioContext = FakeAudioContext;
  return log;
}

test("starting plays the first ring at once, and stopping closes the audio and ends the repeats", async () => {
  const log = install();
  const ring = createRingtone();

  ring.start();
  assert.equal(log.contexts, 1);
  assert.equal(log.started, 4); // two bursts, each with two tones

  ring.stop();
  assert.equal(log.closed, 1);
  const before = log.started;
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(log.started, before);
});

test("starting twice does not make a second sound, and stopping twice is harmless", () => {
  const log = install();
  const ring = createRingtone();

  ring.start();
  ring.start();
  ring.stop();
  ring.stop();

  assert.equal(log.contexts, 1);
  assert.equal(log.closed, 1);
});

test("without audio support nothing breaks", () => {
  delete (globalThis as { AudioContext?: unknown }).AudioContext;
  const ring = createRingtone();

  assert.doesNotThrow(() => {
    ring.start();
    ring.stop();
  });
});

test("customers get a plain message; the troubleshooting hint appears only on a development machine", async () => {
  const { assistantUnavailableMessage } = await import("../lib/ringtone.ts");
  const customer = assistantUnavailableMessage(false);
  const developer = assistantUnavailableMessage(true);

  assert.equal(customer, "The AI assistant is temporarily unavailable. Please try again in a few minutes.");
  for (const technical of ["agent.py", "livekit", ".env", "uv run", "registered worker", "developer"]) {
    assert.equal(customer.toLowerCase().includes(technical), false, technical);
  }
  assert.ok(developer.startsWith(customer));
  assert.match(developer, /uv run python src\/agent\.py start/);
});
