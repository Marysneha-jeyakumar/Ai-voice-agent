// The languages the assistant speaks, and the messages the language selector exchanges with the voice
// assistant during a call (LiveKit RPC, the same channel the contact card uses). No imports, so it is
// easy to test and safe in browser code.

export const LANGUAGES = [
  { code: "en", name: "English" },
  { code: "ta", name: "தமிழ் (Tamil)" },
  { code: "si", name: "සිංහල (Sinhala)" },
] as const;

export type LanguageCode = (typeof LANGUAGES)[number]["code"];

/** English unless the customer chooses another. */
export const DEFAULT_LANGUAGE: LanguageCode = "en";

/** browser -> assistant: the customer picked a language. The reply says what really happened. */
export const LANGUAGE_SET_METHOD = "language.set";
/** assistant -> browser: the language recognition and the voice are really using now. */
export const LANGUAGE_CHANGED_METHOD = "language.changed";

export function isLanguageCode(value: unknown): value is LanguageCode {
  return LANGUAGES.some((item) => item.code === value);
}

export function languageName(code: string): string {
  return LANGUAGES.find((item) => item.code === code)?.name ?? code;
}

function parseObject(raw: string): Record<string, unknown> | null {
  try {
    const data: unknown = JSON.parse(raw);
    return typeof data === "object" && data !== null ? (data as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

/** The assistant announcing the language in use. Anything else is ignored. */
export function parseLanguageChanged(raw: string): LanguageCode | null {
  const body = parseObject(raw);
  return body && isLanguageCode(body.language) ? body.language : null;
}

/**
 * The assistant's answer to a request. `ok` is true only when the assistant says the change
 * happened; `language` is what it is really using, which is what the selector must show.
 */
export function parseLanguageReply(raw: string): { ok: boolean; language: LanguageCode | null } {
  const body = parseObject(raw);
  if (!body) return { ok: false, language: null };
  return { ok: body.ok === true, language: isLanguageCode(body.language) ? body.language : null };
}

export function languageRequest(code: LanguageCode): string {
  return JSON.stringify({ language: code });
}

/** The line shown when a change was not confirmed. It names what is really in use. */
export function languageFailureText(actual: string | null): string {
  return actual
    ? `The language could not be changed. The assistant is still using ${languageName(actual)}.`
    : "The assistant could not be reached. The language was not changed.";
}
