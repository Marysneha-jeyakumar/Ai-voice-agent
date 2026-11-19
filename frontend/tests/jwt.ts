// Test helper: reads the claims of a LiveKit token (no verification: it only inspects what was signed).
export function decodeJwt(token: string): { sub: string; exp: number; nbf: number; video: Record<string, unknown>; roomConfig?: unknown } {
  return JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString("utf8"));
}
