import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { decodeJwt } from "./jwt.ts";
import { EMPLOYEE_IDENTITY_PREFIX, createEmployeeToken } from "../lib/livekit-token.ts";
import { verifyEmployeeReady, type RoomParticipant } from "../lib/room-check.ts";
import { TRANSFER_TEXT, canCancel, humanActive, isEmployee, parseTransferState } from "../lib/transfer-status.ts";

const text = (path: string) => readFileSync(path, "utf8");
const KEYS = { apiKey: "devkey", apiSecret: "a-long-test-secret-that-is-not-real-0123456789" };
const EMP = "0b6a5b0e-5d1f-4a52-9d50-6a1c1e0f0a11"; // the transfer id: the identity belongs to the transfer, not the person

// ---- the employee's token ----------------------------------------------------------------------------------------------------

test("the employee token is for one team member and exactly one existing customer room", async () => {
  const claims = decodeJwt(await createEmployeeToken(KEYS, { room: "call-abc", transferId: EMP, secondsLeft: 50 }));

  assert.equal(claims.sub, `${EMPLOYEE_IDENTITY_PREFIX}${EMP}`);
  assert.equal(claims.video.room, "call-abc");
  assert.equal(claims.video.roomJoin, true);
});

test("it can publish microphone audio only: no camera, no screen, no data, no room administration", async () => {
  const video = decodeJwt(await createEmployeeToken(KEYS, { room: "call-abc", transferId: EMP, secondsLeft: 50 })).video;

  assert.deepEqual((video as Record<string, unknown>).canPublishSources, ["microphone"]);
  assert.equal(video.canPublish, true);
  assert.equal(video.canSubscribe, true); // to hear the customer
  for (const forbidden of ["roomAdmin", "roomCreate", "roomList", "roomRecord", "canPublishData", "hidden", "recorder"]) {
    assert.ok(!video[forbidden], forbidden);
  }
});

test("no assistant is dispatched by an employee token", async () => {
  const claims = decodeJwt(await createEmployeeToken(KEYS, { room: "call-abc", transferId: EMP, secondsLeft: 50 }));

  assert.equal(claims.roomConfig, undefined);
  assert.equal(JSON.stringify(claims).includes("agent"), false);
});

test("the token lives no longer than the connection deadline, and never more than two minutes", async () => {
  const ttl = async (secondsLeft: number) => {
    const claims = decodeJwt(await createEmployeeToken(KEYS, { room: "r", transferId: EMP, secondsLeft }));
    return claims.exp - claims.nbf;
  };

  assert.equal(await ttl(30), 30);
  assert.equal(await ttl(1), 5); // never a token that is already useless
  assert.equal(await ttl(9999), 120);
});

// ---- server-side check that the team member is really connected ------------------------------------------------------------------

const customer: RoomParticipant = { identity: "web-1", state: 2 };
const employee = (extra: Partial<RoomParticipant> = {}): RoomParticipant => ({
  identity: `employee-${EMP}`,
  state: 2,
  tracks: [{ source: 2, type: 0, muted: false }],
  ...extra,
});
const room = (people: RoomParticipant[]) => ({ listParticipants: async () => people });
const check = (people: RoomParticipant[]) => verifyEmployeeReady(room(people), "call-1", `employee-${EMP}`, "web-1");

test("ready only when the right employee is active with a published microphone and the customer is there", async () => {
  assert.deepEqual(await check([customer, employee()]), { ok: true });
});

test("accepting or holding a token is not enough: the employee must be in the room", async () => {
  assert.deepEqual(await check([customer]), { ok: false, reason: "employee_missing" });
});

test("a different team member's identity does not count", async () => {
  const other = employee({ identity: "employee-someone-else" });
  assert.deepEqual(await check([customer, other]), { ok: false, reason: "employee_missing" });
});

test("a joining or disconnected participant is not an active connection", async () => {
  for (const state of [0, 1, 3]) assert.deepEqual(await check([customer, employee({ state })]), { ok: false, reason: "not_active" }, String(state));
});

test("no published microphone means not ready (camera or screen tracks do not count)", async () => {
  assert.deepEqual(await check([customer, employee({ tracks: [] })]), { ok: false, reason: "no_microphone" });
  assert.deepEqual(await check([customer, employee({ tracks: [{ source: 1, type: 1 }] })]), { ok: false, reason: "no_microphone" });
});

test("the customer must still be connected", async () => {
  assert.deepEqual(await check([employee()]), { ok: false, reason: "customer_missing" });
});

// ---- server actions ------------------------------------------------------------------------------------------------------------------

test("the call actions check the role, take the id from the session, and re-check the room on the server", () => {
  const source = text("app/employee/actions.ts");
  for (const name of ["joinHumanCall", "confirmHumanReady", "endHumanCall"]) {
    const start = source.indexOf(`export async function ${name}`);
    assert.ok(start >= 0, name);
    const body = source.slice(start, source.indexOf("\n}", start));
    assert.match(body, /await requireEmployee\(\);\s*\n\s*const employeeId = await sessionEmployeeId\(\);/, name);
    assert.equal(/formData/.test(body), false, name);
  }
  const confirm = source.slice(source.indexOf("export async function confirmHumanReady"));
  assert.ok(confirm.indexOf("verifyEmployeeReady") < confirm.indexOf("/connected"), "LiveKit is asked BEFORE the transfer is marked connected");
  assert.match(source, /createEmployeeToken\(credentials, \{ room: join\.room, transferId, secondsLeft: join\.seconds_left \}\)/);
});

test("LiveKit credentials and the room API stay on the server", () => {
  assert.match(text("lib/livekit-admin.ts"), /import "server-only"/);
  for (const path of ["components/employee/human-call.tsx", "components/employee/human-support.tsx", "components/voice-assistant.tsx", "lib/room-check.ts", "lib/transfer-status.ts"]) {
    const source = text(path);
    for (const secret of ["LIVEKIT_API_SECRET", "LIVEKIT_API_KEY", "AGENT_API_KEY", "process.env", "livekit-server-sdk", "AccessToken"]) {
      assert.equal(source.includes(secret), false, `${path} mentions ${secret}`);
    }
  }
});

// ---- the customer's screen ------------------------------------------------------------------------------------------------------------

test("the assistant's messages are accepted only when they name a known state", () => {
  assert.equal(parseTransferState('{"state":"connected"}'), "connected");
  for (const bad of ['{"state":"weird"}', "{}", "nope", "[]"]) assert.equal(parseTransferState(bad), null, bad);
  for (const state of ["waiting", "connecting", "connected", "unavailable", "cancelled", "ended"] as const) assert.ok(TRANSFER_TEXT[state]);
});

test("cancel is offered only while waiting or connecting; the human call hides the assistant's controls", () => {
  assert.equal(canCancel("waiting"), true);
  assert.equal(canCancel("connecting"), true);
  for (const state of ["connected", "unavailable", "cancelled", "ended", null] as const) assert.equal(canCancel(state), false, String(state));
  assert.equal(humanActive("connected"), true);
  assert.equal(humanActive("ended"), true);
  assert.equal(humanActive("waiting"), false);
  assert.equal(isEmployee("employee-1"), true);
  assert.equal(isEmployee("web-1"), false);
});

test("after the assistant leaves, the customer's page does not end the call by itself", () => {
  const source = text("components/voice-assistant.tsx");

  assert.match(source, /!onHuman && waitExpired\(state, waited\)/); // the assistant's absence is expected, not an error
  assert.match(source, /const ringing = !onHuman && shouldRing/);
  assert.match(source, /onDisconnected=\{\(\) => end\(\)\}/); // only the customer's own connection ends it
  assert.ok(source.includes('room.on("participantDisconnected", left)'), "the team member leaving is shown, not the assistant");
  assert.ok(source.includes("{!onHuman && (") && source.includes("endCall()"), "the customer's own end-call button stays");
  assert.ok(source.includes("fromAgent(data.callerIdentity) ? parseTransferState"), "status messages only from the assistant");
});

test("the employee panel asks for the microphone first and never shows connected before the server confirms", () => {
  const panel = text("components/employee/human-support.tsx");
  const call = text("components/employee/human-call.tsx");

  assert.ok(panel.indexOf("getUserMedia") < panel.indexOf("joinHumanCall(item.transfer_id)"), "the microphone permission comes first");
  assert.match(call, /const result = await confirmHumanReady\(transferId\);\s*\n\s*if \(result\.ok\) \{\s*\n\s*if \(!cancelled\) setLive\(true\)/);
  assert.match(call, /audioCaptureDefaults: \{ noiseSuppression: true, echoCancellation: true, autoGainControl: true \}/);
  assert.ok(call.includes("Mute") && call.includes("End call"));
  assert.ok(panel.includes("sendHeartbeat") && !call.includes("clearInterval"), "the existing heartbeat keeps running during the call");
});

test("the customer is told clearly when a call with a team member ends, and the room closing does not restart anything", () => {
  const source = text("components/voice-assistant.tsx");

  assert.ok(source.includes("The call with the team member has ended. Thank you for calling TaskForce AI."));
  assert.match(source, /if \(transferState === "connected"\) onTeamMember\(\);/);
  assert.match(source, /onDisconnected=\{\(\) => end\(\)\}/); // a closed room ends the page's call once, with no reconnect or new call
  assert.equal(/fetch\("\/api\/livekit\/token"/.test(source.slice(source.indexOf("function end("))), false, "ending never starts another call");
});

test("a second transfer for the same employee gets a different participant identity", async () => {
  const one = decodeJwt(await createEmployeeToken(KEYS, { room: "call-abc", transferId: "t-1", secondsLeft: 50 })).sub;
  const two = decodeJwt(await createEmployeeToken(KEYS, { room: "call-abc", transferId: "t-2", secondsLeft: 50 })).sub;

  assert.notEqual(one, two); // revoking the first can never affect the second
  assert.ok(one.startsWith(EMPLOYEE_IDENTITY_PREFIX) && two.startsWith(EMPLOYEE_IDENTITY_PREFIX));
});
