"use client";

import { LiveKitRoom, RoomAudioRenderer, useConnectionState, useLocalParticipant, useRoomContext, useTranscriptions, useVoiceAssistant } from "@livekit/components-react";
import { ConnectionState, ParticipantKind } from "livekit-client";
import { Bell, BellOff, Mic, MicOff, Phone, PhoneOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { BookingCard } from "@/components/booking-card";
import { ContactConfirmation } from "@/components/contact-confirmation";
import { Button, Card, ErrorMessage } from "@/components/ui";
import { assistantJoined, assistantUnavailableMessage, createRingtone, shouldRing, waitExpired } from "@/lib/ringtone";
import { parseBookingPayload, parseShowPayload, parseSubmitReply, type BookingPayload, type FormErrors, type ShowPayload } from "@/lib/contact";

const LANGUAGES = [
  { code: "en", name: "English" },
  { code: "ta", name: "தமிழ் (Tamil)" },
  { code: "si", name: "සිංහල (Sinhala)" },
] as const;

type Phase = "idle" | "starting" | "live" | "ended";
interface CallSession {
  token: string;
  serverUrl: string;
  maxSeconds: number;
}

function micMessage(error: unknown): string {
  const name = (error as { name?: string })?.name;
  if (name === "NotAllowedError" || name === "SecurityError")
    return "Microphone access was blocked. Allow the microphone in your browser's address bar, then try again.";
  if (name === "NotFoundError") return "No microphone was found. Connect one and try again.";
  return "The microphone could not be started. Check that no other app is using it.";
}

export function VoiceAssistant({ signedIn = false, showTechnicalHints = false }: { signedIn?: boolean; showTechnicalHints?: boolean }) {
  const [language, setLanguage] = useState<string>("en");
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState<string | null>(null);
  const [session, setSession] = useState<CallSession | null>(null);
  // The real booking result sent by the assistant. It stays on screen after the call ends.
  const [booking, setBooking] = useState<BookingPayload | null>(null);

  async function start() {
    setError(null);
    setBooking(null);
    setPhase("starting");

    try {
      // Ask for the microphone first, so a refusal is explained before a call is created.
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach((track) => track.stop());
    } catch (cause) {
      setPhase("idle");
      setError(micMessage(cause));
      return;
    }

    try {
      const response = await fetch("/api/livekit/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.message ?? "The call could not be started.");
      setSession(body as CallSession);
      setPhase("live");
    } catch (cause) {
      setPhase("idle");
      setError(cause instanceof Error ? cause.message : "The call could not be started.");
    }
  }

  function end(message?: string) {
    setSession(null); // Unmounting the room disconnects from LiveKit.
    setPhase("ended");
    if (message) setError(message);
  }

  return (
    <div className="grid gap-4">
    <Card>
      {error && <div className="mb-4"><ErrorMessage>{error}</ErrorMessage></div>}

      {phase === "live" && session ? (
        <LiveKitRoom
          serverUrl={session.serverUrl}
          token={session.token}
          connect
          audio
          video={false}
          onDisconnected={() => end()}
          onError={() => end("The connection was lost. You can start a new conversation.")}
          onMediaDeviceFailure={() => end("The microphone stopped working. Check it and start again.")}
        >
          <RoomAudioRenderer />
          <CallPanel maxSeconds={session.maxSeconds} onEnd={end} showTechnicalHints={showTechnicalHints} onBooking={(b) => setBooking({ ...b, signed_in: signedIn || b.signed_in })} />
        </LiveKitRoom>
      ) : (
        <div className="grid gap-4">
          <fieldset>
            <legend className="mb-2 text-sm font-medium text-slate-700">Language</legend>
            <div className="flex flex-wrap gap-2">
              {LANGUAGES.map((item) => (
                <label key={item.code} className={`cursor-pointer rounded-lg border px-3 py-2 text-sm ${language === item.code ? "border-brand bg-brand text-white" : "border-slate-300 bg-white text-slate-800"}`}>
                  <input type="radio" name="language" value={item.code} checked={language === item.code} onChange={() => setLanguage(item.code)} className="sr-only" />
                  {item.name}
                </label>
              ))}
            </div>
            <p className="mt-2 text-xs text-slate-500">You can also just switch language while speaking.</p>
          </fieldset>
          <div>
            <Button onClick={start} loading={phase === "starting"}>
              <Phone className="size-4" aria-hidden /> {phase === "ended" ? "Start a new call" : "Start call"}
            </Button>
          </div>
          {phase === "ended" && !error && <p role="status" className="text-sm text-slate-600">The call has ended. Thank you for talking to us.</p>}
        </div>
      )}
    </Card>
    {booking && <BookingCard booking={booking} />}
    </div>
  );
}

function CallPanel({ maxSeconds, onEnd, onBooking, showTechnicalHints }: { maxSeconds: number; onEnd: (message?: string) => void; onBooking: (booking: BookingPayload) => void; showTechnicalHints: boolean }) {
  const room = useRoomContext();
  const connection = useConnectionState();
  const { state } = useVoiceAssistant();
  const { localParticipant, isMicrophoneEnabled } = useLocalParticipant();
  const captions = useTranscriptions();
  const [remaining, setRemaining] = useState(maxSeconds);
  const [request, setRequest] = useState<(ShowPayload & { agent: string }) | null>(null);
  const bookingCallback = useRef(onBooking);
  useEffect(() => {
    bookingCallback.current = onBooking;
  });

  // The assistant talks to this page over LiveKit RPC. Only the agent participant is listened to:
  // LiveKit sets callerIdentity, so another participant cannot pose as the assistant.
  useEffect(() => {
    const me = room.localParticipant;
    const fromAgent = (id: string) => room.remoteParticipants.get(id)?.kind === ParticipantKind.AGENT;
    const no = JSON.stringify({ ok: false });

    me.registerRpcMethod("contact.show", async (data) => {
      const payload = fromAgent(data.callerIdentity) ? parseShowPayload(data.payload) : null;
      if (!payload) return no;
      setRequest({ ...payload, agent: data.callerIdentity });
      return JSON.stringify({ ok: true });
    });
    me.registerRpcMethod("contact.close", async (data) => {
      if (!fromAgent(data.callerIdentity)) return no;
      try {
        const id = (JSON.parse(data.payload) as { confirmation_id?: string }).confirmation_id;
        setRequest((current) => (current && current.confirmation_id === id ? null : current));
      } catch {
        /* ignore */
      }
      return JSON.stringify({ ok: true });
    });
    me.registerRpcMethod("booking.show", async (data) => {
      const payload = fromAgent(data.callerIdentity) ? parseBookingPayload(data.payload) : null;
      if (!payload) return no;
      bookingCallback.current(payload);
      return JSON.stringify({ ok: true });
    });

    return () => {
      for (const method of ["contact.show", "contact.close", "booking.show"]) me.unregisterRpcMethod(method);
    };
  }, [room]);

  async function answer(payload: object): Promise<string> {
    if (!request) return JSON.stringify({ ok: false });
    return room.localParticipant.performRpc({
      destinationIdentity: request.agent,
      method: "contact.submit",
      payload: JSON.stringify(payload),
      responseTimeout: 15000,
    });
  }

  async function confirmContact(payload: object): Promise<FormErrors | null> {
    try {
      const reply = parseSubmitReply(await answer(payload));
      if (reply.ok) setRequest(null);
      return reply.ok ? null : reply.errors;
    } catch {
      return { form: "The assistant could not be reached. Please try again." };
    }
  }

  async function cancelContact() {
    const id = request?.confirmation_id;
    setRequest(null); // back to the conversation, whatever the answer
    try {
      await room.localParticipant.performRpc({
        destinationIdentity: request?.agent ?? "",
        method: "contact.submit",
        payload: JSON.stringify({ action: "cancel", confirmation_id: id }),
        responseTimeout: 10000,
      });
    } catch {
      /* the assistant also drops it by itself after a while */
    }
  }

  // Leaving or closing the page ends the call instead of leaving a room open.
  useEffect(() => {
    const leave = () => void room.disconnect();
    window.addEventListener("pagehide", leave);
    return () => window.removeEventListener("pagehide", leave);
  }, [room]);

  useEffect(() => {
    const timer = window.setInterval(() => setRemaining((seconds) => seconds - 1), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (remaining <= 0) onEnd("The maximum call length was reached. You can start a new call.");
  }, [remaining, onEnd]);

  // While the assistant has not joined yet: ring, and give up after 25 seconds with a clear message.
  const waited = maxSeconds - remaining;
  const [ringOn, setRingOn] = useState(true);
  const ringing = shouldRing({ agentState: state, enabled: ringOn, waitedSeconds: waited });

  useEffect(() => {
    if (!ringing) return;
    const ring = createRingtone();
    ring.start();
    return () => ring.stop();
  }, [ringing]);

  useEffect(() => {
    if (waitExpired(state, waited)) onEnd(assistantUnavailableMessage(showTechnicalHints));
  }, [state, waited, onEnd, showTechnicalHints]);

  const connecting = connection !== ConnectionState.Connected;
  const label = connecting
    ? "Connecting..."
    : state === "listening" ? "Listening"
    : state === "thinking" ? "Thinking"
    : state === "speaking" ? "Speaking"
    : "Connecting you to the assistant...";
  const active = !connecting && (state === "listening" || state === "speaking");

  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status" aria-live="polite" className="flex items-center gap-2 text-lg font-medium text-brand">
          <span className={`size-2.5 rounded-full ${connecting ? "bg-amber-500" : "bg-emerald-500"}`} aria-hidden />
          {label}
        </p>
        <p className="text-sm tabular-nums text-slate-600">{Math.floor(Math.max(remaining, 0) / 60)}:{String(Math.max(remaining, 0) % 60).padStart(2, "0")} left</p>
      </div>

      <div aria-hidden className="flex h-16 items-center justify-center gap-1.5 rounded-lg bg-slate-50">
        {[0, 1, 2, 3, 4, 5, 6].map((bar) => (
          <span
            key={bar}
            className={`w-2 rounded-full ${state === "speaking" ? "bg-accent" : "bg-brand/60"} ${active ? "animate-pulse" : ""}`}
            style={{ height: active ? `${28 + ((bar * 37) % 60)}%` : "12%", animationDelay: `${bar * 90}ms` }}
          />
        ))}
      </div>

      {request && <ContactConfirmation key={request.confirmation_id} request={request} onConfirm={confirmContact} onCancel={() => void cancelContact()} />}

      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" onClick={() => void localParticipant.setMicrophoneEnabled(!isMicrophoneEnabled)} aria-pressed={!isMicrophoneEnabled}>
          {isMicrophoneEnabled ? <Mic className="size-4" aria-hidden /> : <MicOff className="size-4" aria-hidden />}
          {isMicrophoneEnabled ? "Mute" : "Unmute"}
        </Button>
        <Button variant="danger" onClick={() => onEnd()}>
          <PhoneOff className="size-4" aria-hidden /> End call
        </Button>
        {!assistantJoined(state) && (
          <Button variant="ghost" onClick={() => setRingOn((on) => !on)} aria-pressed={!ringOn}>
            {ringOn ? <Bell className="size-4" aria-hidden /> : <BellOff className="size-4" aria-hidden />}
            Ringtone {ringOn ? "on" : "off"}
          </Button>
        )}
      </div>

      <div aria-live="polite" className="max-h-56 overflow-y-auto rounded-lg border border-slate-200 p-3 text-sm">
        {captions.length === 0 ? (
          <p className="text-slate-500">Captions will appear here.</p>
        ) : (
          captions.slice(-8).map((line, index) => (
            <p key={`${line.streamInfo.id}-${index}`} className="py-0.5">
              <span className="font-medium text-brand">{line.participantInfo.identity === localParticipant.identity ? "You" : "Assistant"}: </span>
              {line.text}
            </p>
          ))
        )}
      </div>
    </div>
  );
}
