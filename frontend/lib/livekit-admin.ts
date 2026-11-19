import "server-only";

import { RoomServiceClient } from "livekit-server-sdk";

import type { RoomLookup } from "@/lib/room-check";

// LiveKit's room API, from the website SERVER only (the secret never reaches a browser).

export function liveKitCredentials(): { apiKey: string; apiSecret: string; serverUrl: string } | null {
  const apiKey = process.env.LIVEKIT_API_KEY;
  const apiSecret = process.env.LIVEKIT_API_SECRET;
  const serverUrl = process.env.LIVEKIT_URL;
  return apiKey && apiSecret && serverUrl ? { apiKey, apiSecret, serverUrl } : null;
}

export function roomLookup(): RoomLookup | null {
  const credentials = liveKitCredentials();
  if (!credentials) return null;
  const host = credentials.serverUrl.replace(/^wss:/, "https:").replace(/^ws:/, "http:");
  return new RoomServiceClient(host, credentials.apiKey, credentials.apiSecret) as unknown as RoomLookup;
}
