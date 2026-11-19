// Decides, from LiveKit's own list of who is in a room, whether a team member really is connected to a
// customer. Pure (no imports), so it is easy to test. The website server asks LiveKit (the browser's
// word is not enough) and only then tells the backend the transfer is connected.

// LiveKit protocol values: ParticipantInfo.State.ACTIVE, TrackSource.MICROPHONE, TrackType.AUDIO.
const ACTIVE = 2;
const MICROPHONE = 2;
const AUDIO = 0;

export interface RoomTrack {
  source?: number;
  type?: number;
  muted?: boolean;
}

export interface RoomParticipant {
  identity: string;
  state?: number;
  tracks?: RoomTrack[];
}

export interface RoomLookup {
  listParticipants(room: string): Promise<RoomParticipant[]>;
}

export type ReadyResult = { ok: true } | { ok: false; reason: "employee_missing" | "not_active" | "no_microphone" | "customer_missing" };

export const READY_MESSAGES: Record<string, string> = {
  employee_missing: "You are not in the customer's call yet.",
  not_active: "Your connection is not active yet.",
  no_microphone: "Your microphone is not being shared yet. Check the browser's microphone permission.",
  customer_missing: "The customer has already left the call.",
};

export async function verifyEmployeeReady(
  client: RoomLookup,
  room: string,
  employeeIdentity: string,
  customerIdentity: string,
): Promise<ReadyResult> {
  const people = await client.listParticipants(room);
  const employee = people.find((person) => person.identity === employeeIdentity);
  if (!employee) return { ok: false, reason: "employee_missing" };
  if (employee.state !== ACTIVE) return { ok: false, reason: "not_active" };
  const hasMicrophone = (employee.tracks ?? []).some((track) => track.source === MICROPHONE && (track.type === undefined || track.type === AUDIO));
  if (!hasMicrophone) return { ok: false, reason: "no_microphone" };
  if (!people.some((person) => person.identity === customerIdentity)) return { ok: false, reason: "customer_missing" };
  return { ok: true };
}
