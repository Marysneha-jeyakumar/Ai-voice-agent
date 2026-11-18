import assert from "node:assert/strict";
import { test } from "node:test";

import { TokenVerifier } from "livekit-server-sdk";

import { createCallToken, parseLanguage } from "../lib/livekit-token.ts";

const settings = { apiKey: "APIkeyForTests", apiSecret: "a-very-long-secret-used-only-in-tests-123456", agentName: "my-agent", joinSeconds: 120 };

async function claims(token: string) {
  return new TokenVerifier(settings.apiKey, settings.apiSecret).verify(token);
}

test("the token is for one room and one participant, with the existing agent dispatched", async () => {
  const token = await createCallToken(settings, { room: "call-1", identity: "web-1", language: "ta" });
  const verified = await claims(token);

  assert.equal(verified.sub, "web-1");
  assert.equal(verified.video?.room, "call-1");
  assert.equal(verified.video?.roomJoin, true);
  assert.equal(verified.video?.roomAdmin, undefined);
  assert.equal(verified.video?.canPublish, true);
  assert.equal(verified.video?.canPublishData, true); // needed for the on-screen cards (LiveKit RPC)
  assert.equal(verified.roomConfig?.agents?.[0]?.agentName, "my-agent");
  assert.equal(verified.attributes?.language, "ta");
  assert.equal(verified.attributes?.client, "web"); // the agent insists on the on-screen confirmation
  assert.equal(verified.attributes?.user_id, undefined); // a guest has no user id
});

test("the token is short-lived and never contains the secret", async () => {
  const token = await createCallToken(settings, { room: "call-1", identity: "web-1", language: "en" });
  const verified = await claims(token);

  assert.ok(verified.exp && verified.nbf !== undefined && verified.exp - Math.floor(Date.now() / 1000) <= 120);
  assert.equal(token.includes(settings.apiSecret), false);
  assert.equal(Buffer.from(token.split(".")[1], "base64url").toString().includes(settings.apiSecret), false);
});

test("a signed-in user's id travels in the signed attributes", async () => {
  const token = await createCallToken(settings, { room: "call-2", identity: "web-2", language: "si", userId: "3f2b8c1e-0c52-4b7e-9a57-3a1d2f6b9c10" });

  assert.equal((await claims(token)).attributes?.user_id, "3f2b8c1e-0c52-4b7e-9a57-3a1d2f6b9c10");
});

test("a token signed with another secret is rejected", async () => {
  const token = await createCallToken(settings, { room: "call-1", identity: "web-1", language: "en" });

  await assert.rejects(new TokenVerifier(settings.apiKey, "another-secret-another-secret-another-123456").verify(token));
});

test("only the three supported languages are accepted", () => {
  assert.equal(parseLanguage("ta"), "ta");
  assert.equal(parseLanguage("si"), "si");
  for (const bad of ["fr", "", undefined, null, 5, "TA", "en; drop"]) assert.equal(parseLanguage(bad), "en");
});
