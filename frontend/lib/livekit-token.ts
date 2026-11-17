// A short-lived LiveKit token for ONE call: its own room and participant, the existing
// agent dispatched by name, and attributes the agent can trust because this server signs them.
// The API secret never leaves the server.
import { AccessToken, RoomAgentDispatch, RoomConfiguration } from "livekit-server-sdk";

export const LANGUAGES = ["en", "ta", "si"] as const;
export type Language = (typeof LANGUAGES)[number];

export function parseLanguage(value: unknown): Language {
  return LANGUAGES.includes(value as Language) ? (value as Language) : "en";
}

export interface TokenSettings {
  apiKey: string;
  apiSecret: string;
  agentName: string;
  /** How long the token can be used to JOIN. Not the call length. */
  joinSeconds: number;
}

export async function createCallToken(
  settings: TokenSettings,
  call: { room: string; identity: string; language: Language; userId?: string },
): Promise<string> {
  const token = new AccessToken(settings.apiKey, settings.apiSecret, {
    identity: call.identity,
    name: "Customer",
    ttl: settings.joinSeconds,
    attributes: {
      // Marks a call that comes from the website, where contact details are confirmed on screen.
      client: "web",
      language: call.language,
      ...(call.userId ? { user_id: call.userId } : {}),
    },
  });

  token.addGrant({
    roomJoin: true,
    room: call.room, // valid for this one room only
    canPublish: true,
    canSubscribe: true,
    canPublishData: false,
  });

  token.roomConfig = new RoomConfiguration({
    agents: [new RoomAgentDispatch({ agentName: settings.agentName })],
    emptyTimeout: 30,
    departureTimeout: 15,
    maxParticipants: 3,
  });

  return token.toJwt();
}
