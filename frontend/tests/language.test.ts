import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  DEFAULT_LANGUAGE,
  LANGUAGES,
  LANGUAGE_CHANGED_METHOD,
  LANGUAGE_SET_METHOD,
  languageFailureText,
  languageName,
  languageRequest,
  parseLanguageChanged,
  parseLanguageReply,
} from "../lib/language.ts";

test("English is the default and the three supported languages are offered", () => {
  assert.equal(DEFAULT_LANGUAGE, "en");
  assert.deepEqual(LANGUAGES.map((item) => item.code), ["en", "ta", "si"]);
});

test("the request names a language and the method names match the assistant's", () => {
  assert.equal(languageRequest("ta"), '{"language":"ta"}');
  assert.equal(LANGUAGE_SET_METHOD, "language.set");
  assert.equal(LANGUAGE_CHANGED_METHOD, "language.changed");
});

test("the assistant's announcement is trusted only when it names a supported language", () => {
  assert.equal(parseLanguageChanged('{"language":"si"}'), "si");
  for (const bad of ['{"language":"fr"}', '{"language":null}', "{}", "nope", "[]", "5"]) assert.equal(parseLanguageChanged(bad), null, bad);
});

test("a change counts only when the assistant says it happened, and the reply says what is really in use", () => {
  assert.deepEqual(parseLanguageReply('{"ok":true,"language":"ta"}'), { ok: true, language: "ta" });
  assert.deepEqual(parseLanguageReply('{"ok":false,"language":"en"}'), { ok: false, language: "en" });
  assert.deepEqual(parseLanguageReply('{"language":"ta"}'), { ok: false, language: "ta" }); // no ok: not a success
  assert.deepEqual(parseLanguageReply('{"ok":true}'), { ok: true, language: null });
  assert.deepEqual(parseLanguageReply("garbage"), { ok: false, language: null });
});

test("a failure names the language that is really in use, or says the assistant could not be reached", () => {
  assert.equal(languageName("ta"), "தமிழ் (Tamil)");
  assert.match(languageFailureText("en"), /still using English/);
  assert.match(languageFailureText(null), /could not be reached.*not changed/);
});

test("the selector changes the shown language only from the assistant's answer, never from the click", () => {
  const source = readFileSync("components/voice-assistant.tsx", "utf8");
  const start = source.indexOf("async function chooseLanguage");
  const body = source.slice(start, source.indexOf("setPendingLanguage(null);", start)); // the whole function, whatever the line endings

  assert.ok(body.includes("performRpc"), "it asks the assistant");
  assert.ok(body.includes("languageCallback.current(reply.language)"), "it shows what the assistant reports");
  assert.equal(/languageCallback\.current\(code\)|onLanguage\(code\)|setLanguage\(code\)/.test(body), false, "never the clicked value");
  assert.ok(source.includes("fromAgent(data.callerIdentity) ? parseLanguageChanged"), "announcements only from the agent");
  assert.ok(source.includes('(default)'), "English is labelled as the default");
});
