"use client";

import { LiveKitRoom, RoomAudioRenderer, useConnectionState, useLocalParticipant, useRemoteParticipants } from "@livekit/components-react";
import { ConnectionState } from "livekit-client";
import { Mic, MicOff, PhoneOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { confirmHumanReady, endHumanCall } from "@/app/employee/actions";
import { Button, Card, ErrorMessage } from "@/components/ui";

// The employee's side of a transferred call, inside the existing Human support panel. The browser's own
// noise suppression and echo cancellation are on, as for customers. Reaching "connected" is decided by the
// website SERVER after it asks LiveKit whether this team member is really in the customer's room with a
// microphone; this page only asks it to check.
const ROOM_OPTIONS = { audioCaptureDefaults: { noiseSuppression: true, echoCancellation: true, autoGainControl: true } };
const CUSTOMER_PREFIX = "web-";
const CUSTOMER_GONE_MS = 4000; // a short network blip is not the customer hanging up
const CHECK_ATTEMPTS = 6;

interface Props {
  transferId: string;
  callReference: string;
  token: string;
  serverUrl: string;
  onClosed: (message: string | null) => void;
}

export function HumanCall({ transferId, callReference, token, serverUrl, onClosed }: Props) {
  return (
    <LiveKitRoom
      serverUrl={serverUrl}
      token={token}
      connect
      audio
      video={false}
      options={ROOM_OPTIONS}
      onDisconnected={() => onClosed(null)}
      onError={() => onClosed("The connection to the call was lost.")}
      onMediaDeviceFailure={() => onClosed("Your microphone stopped working. Check it and join again.")}
    >
      <RoomAudioRenderer />
      <CallPanel transferId={transferId} callReference={callReference} onClosed={onClosed} />
    </LiveKitRoom>
  );
}

function CallPanel({ transferId, callReference, onClosed }: { transferId: string; callReference: string; onClosed: (message: string | null) => void }) {
  const connection = useConnectionState();
  const { localParticipant, isMicrophoneEnabled, microphoneTrack } = useLocalParticipant();
  const remote = useRemoteParticipants();
  const [live, setLive] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const closing = useRef(false);
  const checking = useRef(false);

  const customerHere = remote.some((participant) => participant.identity.startsWith(CUSTOMER_PREFIX));
  const customerSeen = useRef(false);
  useEffect(() => {
    if (customerHere) customerSeen.current = true;
  }, [customerHere]);

  async function finish(reason: "employee_ended" | "customer_left", message: string | null) {
    if (closing.current) return;
    closing.current = true;
    try {
      await endHumanCall(transferId, reason);
    } catch {
      /* the backend also closes a call whose employee stops sending heartbeats */
    }
    onClosed(message);
  }

  // Once connected and the microphone is published, ask the server to verify and mark the call connected.
  const connected = connection === ConnectionState.Connected;
  const published = Boolean(microphoneTrack);
  useEffect(() => {
    if (!connected || !published || live || checking.current) return;
    checking.current = true;
    let cancelled = false;
    (async () => {
      let lastMessage = "The call could not be confirmed.";
      for (let attempt = 0; attempt < CHECK_ATTEMPTS && !cancelled; attempt++) {
        try {
          const result = await confirmHumanReady(transferId);
          if (result.ok) {
            if (!cancelled) setLive(true);
            return;
          }
          lastMessage = result.message;
          if (result.code === "customer_missing" || result.code === "request_cancelled" || result.code === "request_expired") break;
        } catch {
          lastMessage = "The call could not be confirmed. Please try again.";
        }
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
      if (!cancelled) {
        setError(lastMessage);
        void finish("employee_ended", lastMessage);
      }
    })();
    return () => {
      cancelled = true;
      checking.current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connected, published, live, transferId]);

  // The customer hanging up ends the whole call.
  useEffect(() => {
    if (!live || customerHere || !customerSeen.current) return;
    const timer = setTimeout(() => void finish("customer_left", "The customer has left the call."), CUSTOMER_GONE_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, customerHere]);

  return (
    <Card>
      <h3 className="mb-1 text-sm font-semibold text-slate-900">
        {live ? `Connected to ${callReference}` : `Joining ${callReference}...`}
      </h3>
      <p className="text-sm text-slate-700" role="status" aria-live="polite">
        {live
          ? customerHere ? "You are talking to the customer." : "The customer is reconnecting..."
          : "Checking that you and the customer can hear each other..."}
      </p>
      {error && <div className="mt-2"><ErrorMessage>{error}</ErrorMessage></div>}
      <div className="mt-3 flex gap-2">
        <Button variant="secondary" onClick={() => void localParticipant.setMicrophoneEnabled(!isMicrophoneEnabled)} aria-pressed={!isMicrophoneEnabled}>
          {isMicrophoneEnabled ? <Mic className="size-4" aria-hidden /> : <MicOff className="size-4" aria-hidden />}
          {isMicrophoneEnabled ? "Mute" : "Unmute"}
        </Button>
        <Button variant="danger" onClick={() => void finish("employee_ended", "The call has ended.")}>
          <PhoneOff className="size-4" aria-hidden /> End call
        </Button>
      </div>
    </Card>
  );
}
