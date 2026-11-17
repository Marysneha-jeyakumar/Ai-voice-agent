import { RoomServiceClient } from "livekit-server-sdk";
import { NextResponse } from "next/server";

import { getSession } from "@/lib/session";
import { createCallToken, parseLanguage } from "@/lib/livekit-token";
import { createLimiter, positiveInt } from "@/lib/rate-limit";

// Public: guests can call. Creates a SEPARATE room and participant for every call and
// signs a short-lived token for that room only. The LiveKit secret stays on the server.

const HOUR = 60 * 60 * 1000;
const guestLimiter = createLimiter(positiveInt(process.env.GUEST_CALLS_PER_HOUR, 5), HOUR);
const userLimiter = createLimiter(positiveInt(process.env.USER_CALLS_PER_HOUR, 15), HOUR);
const MAX_CALL_SECONDS = positiveInt(process.env.MAX_CALL_SECONDS, 600);

export async function POST(request: Request) {
  const apiKey = process.env.LIVEKIT_API_KEY;
  const apiSecret = process.env.LIVEKIT_API_SECRET;
  const serverUrl = process.env.LIVEKIT_URL;

  if (!apiKey || !apiSecret || !serverUrl) {
    return NextResponse.json({ error: "not_configured", message: "Voice calls are not available right now." }, { status: 503 });
  }

  const session = await getSession();
  const userId = session?.user?.id;

  const forwarded = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  const limit = userId ? userLimiter.check(`user:${userId}`) : guestLimiter.check(`ip:${forwarded || "local"}`);
  if (!limit.ok) {
    return NextResponse.json(
      { error: "rate_limited", message: "Too many calls were started. Please try again later." },
      { status: 429, headers: { "Retry-After": String(limit.retryAfterSeconds) } },
    );
  }

  let language = "en";
  try {
    language = ((await request.json()) as { language?: string }).language ?? "en";
  } catch {
    /* no body: English */
  }

  const id = crypto.randomUUID();
  const room = `call-${id}`;
  const identity = `web-${id}`;

  const token = await createCallToken(
    {
      apiKey,
      apiSecret,
      agentName: process.env.LIVEKIT_AGENT_NAME || "my-agent",
      joinSeconds: 120,
    },
    { room, identity, language: parseLanguage(language), userId },
  );

  // Backstop for the call length: the page ends the call itself, and this closes the room
  // if the page does not. A timer lives in this process only (see the README limitations).
  const restUrl = serverUrl.replace(/^wss:/, "https:").replace(/^ws:/, "http:");
  setTimeout(() => {
    new RoomServiceClient(restUrl, apiKey, apiSecret).deleteRoom(room).catch(() => undefined);
  }, (MAX_CALL_SECONDS + 30) * 1000).unref();

  return NextResponse.json({ token, serverUrl, room, maxSeconds: MAX_CALL_SECONDS });
}
