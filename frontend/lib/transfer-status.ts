// What the customer's screen shows while a team member is requested, and the rules around it. No imports:
// safe in the browser and easy to test. The assistant announces changes over LiveKit RPC (transfer.status);
// once the assistant has left, the screen keeps working from the room itself (the team member's own
// connection), not from the assistant.

export const TRANSFER_STATUS_METHOD = "transfer.status"; // assistant -> browser
export const TRANSFER_CANCEL_METHOD = "transfer.cancel"; // browser -> assistant
export const EMPLOYEE_PREFIX = "employee-";

export type TransferState = "waiting" | "connecting" | "connected" | "unavailable" | "cancelled" | "ended";

const STATES: TransferState[] = ["waiting", "connecting", "connected", "unavailable", "cancelled", "ended"];

export function parseTransferState(raw: string): TransferState | null {
  try {
    const data: unknown = JSON.parse(raw);
    const state = typeof data === "object" && data !== null ? (data as { state?: unknown }).state : null;
    return STATES.includes(state as TransferState) ? (state as TransferState) : null;
  } catch {
    return null;
  }
}

export const TRANSFER_TEXT: Record<TransferState, string> = {
  waiting: "Checking whether a team member is available...",
  connecting: "A team member is connecting...",
  connected: "Connected to a team member.",
  unavailable: "No team member is available right now. The assistant is still here to help.",
  cancelled: "The request for a team member was cancelled.",
  ended: "The call with the team member has ended.",
};

/** The cancel button is offered only before a team member is on the call. */
export function canCancel(state: TransferState | null): boolean {
  return state === "waiting" || state === "connecting";
}

/** From the moment a team member is on the call the assistant is gone: its controls are hidden and its
 * "assistant has not joined" timers must not end the call. */
export function humanActive(state: TransferState | null): boolean {
  return state === "connected" || state === "ended";
}

export function isEmployee(identity: string): boolean {
  return identity.startsWith(EMPLOYEE_PREFIX);
}
