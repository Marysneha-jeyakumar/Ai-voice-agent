"use client";

import { useCallback, useEffect, useState } from "react";
import { Headset, PhoneCall } from "lucide-react";

import { acceptTransfer, declineTransfer, joinHumanCall, pollTransfers, sendHeartbeat, setAvailability } from "@/app/employee/actions";
import { HumanCall } from "@/components/employee/human-call";
import { Button, Card, ErrorMessage, StatusBadge } from "@/components/ui";
import { LANGUAGE_LABELS, label } from "@/lib/format";
import {
  POLL_MS,
  callerLabel,
  heartbeatMs,
  presenceText,
  refusalText,
  requestIsGone,
  secondsLeft,
  shouldRun,
  withoutTransfer,
  type Availability,
  type IncomingTransfer,
  type Presence,
  type TransferActionResult,
} from "@/lib/transfers";

/**
 * The employee's availability control and incoming human-assistance requests, inside the one dashboard.
 * Everything shown is what the backend confirmed: the buttons never display "Available" on their own.
 * While available (or holding a call) one heartbeat loop and one polling loop run; both stop when the
 * employee goes offline, the backend says so, or the page is left. Each loop waits for its previous
 * request to finish, so requests never overlap. Joining the customer's audio belongs to the next phase.
 */
export function HumanSupport() {
  const [presence, setPresence] = useState<Presence | null>(null);
  const [incoming, setIncoming] = useState<IncomingTransfer[]>([]);
  const [active, setActive] = useState<IncomingTransfer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [working, setWorking] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  // The call this employee has joined (token and room details come from the server action only).
  const [joined, setJoined] = useState<{ transferId: string; callReference: string; token: string; serverUrl: string } | null>(null);

  // Applies a backend answer from the poll. A failed poll keeps what is shown and tries again.
  const apply = useCallback((result: TransferActionResult) => {
    if (!result.ok || !result.snapshot) {
      setError(result.message);
      return;
    }
    setError(null);
    setPresence(result.snapshot.presence);
    setIncoming(result.snapshot.incoming);
    setActive(result.snapshot.active);
  }, []);

  // Once on load: show what the backend says (read-only; it does not make anyone available).
  useEffect(() => {
    let cancelled = false;
    pollTransfers()
      .then((result) => !cancelled && apply(result))
      .catch(() => !cancelled && setError("The team service could not be reached."));
    return () => {
      cancelled = true;
    };
  }, [apply]);

  const running = shouldRun(presence);
  const beatEvery = heartbeatMs(presence);

  // The two loops. They exist only while the backend says the employee is available or busy, and are
  // cleaned up when that changes or the component unmounts, so there is never a second pair.
  useEffect(() => {
    if (!running) return;
    let stopped = false;
    let pollTimer: ReturnType<typeof setTimeout> | undefined;
    let beatTimer: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        const result = await pollTransfers();
        if (!stopped) apply(result);
      } catch {
        if (!stopped) setError("The team service could not be reached.");
      }
      if (!stopped) pollTimer = setTimeout(poll, POLL_MS);
    };

    const beat = async () => {
      try {
        const result = await sendHeartbeat();
        if (!stopped && result.ok && result.presence) setPresence(result.presence);
        else if (!stopped && !result.ok) setError(result.message);
      } catch {
        if (!stopped) setError("The team service could not be reached.");
      }
      if (!stopped) beatTimer = setTimeout(beat, beatEvery);
    };

    pollTimer = setTimeout(poll, POLL_MS);
    beatTimer = setTimeout(beat, beatEvery);
    return () => {
      stopped = true;
      clearTimeout(pollTimer);
      clearTimeout(beatTimer);
    };
  }, [running, beatEvery, apply]);

  // A one-second tick for the countdown, only while something is on screen. Display only.
  const showingTime = incoming.length > 0 || active !== null;
  useEffect(() => {
    if (!showingTime) return;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [showingTime]);

  async function choose(availability: Availability) {
    if (working) return; // the buttons are disabled meanwhile; this stops a double click
    setWorking("availability");
    setNotice(null);
    try {
      const result = await setAvailability(availability);
      if (result.ok && result.presence) {
        setPresence(result.presence); // only what the backend confirmed
        setError(null);
        if (result.presence.status === "offline") setIncoming([]);
      } else {
        setError(result.message);
      }
    } catch {
      setError("The availability could not be changed. Please try again.");
    } finally {
      setWorking(null);
    }
  }

  async function accept(item: IncomingTransfer) {
    if (working) return; // the buttons are disabled meanwhile; this stops a double click
    setWorking(item.transfer_id);
    setNotice(null);
    try {
      const result = await acceptTransfer(item.transfer_id);
      if (result.ok && result.transfer) {
        setActive(result.transfer);
        setIncoming((list) => withoutTransfer(list, item.transfer_id));
        setPresence((current) => (current ? { ...current, status: "busy" } : current));
        setNotice(result.message);
        setError(null);
      } else {
        if (requestIsGone(result.code)) setIncoming((list) => withoutTransfer(list, item.transfer_id));
        setError(refusalText(result.code, result.message));
      }
    } catch {
      setError("The request could not be accepted. Please try again.");
    } finally {
      setWorking(null);
    }
  }

  async function decline(item: IncomingTransfer) {
    if (working) return; // the buttons are disabled meanwhile; this stops a double click
    setWorking(item.transfer_id);
    setNotice(null);
    try {
      const result = await declineTransfer(item.transfer_id);
      if (result.ok || requestIsGone(result.code)) setIncoming((list) => withoutTransfer(list, item.transfer_id));
      if (!result.ok) setError(refusalText(result.code, result.message));
      else setError(null);
    } catch {
      setError("The request could not be declined. Please try again.");
    } finally {
      setWorking(null);
    }
  }

  async function joinCall(item: IncomingTransfer) {
    if (working || inCall) return;
    setWorking(item.transfer_id);
    setError(null);
    try {
      // Ask for the microphone first: a refusal is explained here, and the customer keeps the assistant.
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((track) => track.stop());
      } catch {
        setError("Microphone access is needed to join. Allow it in the browser's address bar and try again.");
        return;
      }
      const result = await joinHumanCall(item.transfer_id);
      if (result.ok && result.token && result.serverUrl) {
        setJoined({ transferId: item.transfer_id, callReference: result.callReference ?? item.call_reference, token: result.token, serverUrl: result.serverUrl });
      } else {
        setError(refusalText(result.code, result.message));
      }
    } catch {
      setError("The call could not be joined. Please try again.");
    } finally {
      setWorking(null);
    }
  }

  function callClosed(message: string | null) {
    setJoined(null);
    setActive(null);
    setNotice(message);
  }

  // If the backend says the assignment is gone (the customer cancelled, it expired), the call panel is
  // simply no longer shown, which also leaves the room.
  const inCall = joined !== null && active !== null;

  const status = presence?.status ?? null;

  return (
    <div className="mb-6 grid gap-3">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Headset className="size-5 text-brand" aria-hidden />
            <h2 className="text-base font-semibold text-slate-900">Human support</h2>
            <span aria-live="polite"><StatusBadge status={status ?? "offline"} text={presenceText(presence)} /></span>
          </div>
          <div className="flex gap-2">
            <Button
              variant={presence?.availability === "available" ? "primary" : "secondary"}
              onClick={() => void choose("available")}
              disabled={working !== null || status === "available" || status === "busy"}
              aria-pressed={status === "available" || status === "busy"}
            >
              Available
            </Button>
            <Button
              variant={status === "offline" ? "primary" : "secondary"}
              onClick={() => void choose("offline")}
              disabled={working !== null || status === "offline"}
              aria-pressed={status === "offline"}
            >
              Offline
            </Button>
          </div>
        </div>
        {presence && !presence.support_open && (
          <p className="mt-2 text-xs text-slate-500">Outside human support hours: customers are not transferred right now.</p>
        )}
      </Card>

      {error && <ErrorMessage>{error}</ErrorMessage>}
      {notice && <p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-900">{notice}</p>}

      {inCall && joined && (
        <HumanCall key={joined.transferId} transferId={joined.transferId} callReference={joined.callReference} token={joined.token} serverUrl={joined.serverUrl} onClosed={callClosed} />
      )}

      {active && !inCall && (
        <Card>
          <h3 className="mb-1 flex items-center gap-2 text-sm font-semibold text-slate-900">
            <PhoneCall className="size-4 text-brand" aria-hidden /> Call accepted: {active.call_reference}
          </h3>
          <p className="text-sm text-slate-700">
            {active.status === "connected" ? "You are connected to this call." : `Join now: this assignment is released in ${secondsLeft(active.connect_deadline_at, now)}s if no connection is made.`}
          </p>
          <div className="mt-3">
            <Button onClick={() => void joinCall(active)} disabled={working !== null}>Join call</Button>
          </div>
        </Card>
      )}

      {incoming.map((item) => (
        <section key={item.transfer_id} aria-label="Incoming customer call" className="rounded-xl border-2 border-brand/40 bg-white p-4 shadow-sm">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <h3 className="flex items-center gap-2 text-base font-semibold text-slate-900">
              <PhoneCall className="size-5 text-brand" aria-hidden /> Incoming customer call
            </h3>
            <span className="text-sm text-slate-600">Waiting {secondsLeft(item.expires_at, now)}s</span>
          </div>
          <dl className="mt-2 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
            <div><dt className="inline text-slate-500">Call: </dt><dd className="inline font-medium">{item.call_reference}</dd></div>
            <div><dt className="inline text-slate-500">Customer: </dt><dd className="inline">{callerLabel(item)}</dd></div>
            <div><dt className="inline text-slate-500">Language: </dt><dd className="inline">{LANGUAGE_LABELS[item.language ?? ""] ?? "Unknown"}</dd></div>
            <div><dt className="inline text-slate-500">Interested in: </dt><dd className="inline">{item.interested_service ? label(item.interested_service) : "Unknown"}</dd></div>
            <div className="sm:col-span-2"><dt className="inline text-slate-500">Reason: </dt><dd className="inline">{item.reason}</dd></div>
            <div className="sm:col-span-2"><dt className="inline text-slate-500">Conversation context: </dt><dd className="inline">{item.handoff_summary ?? "No summary available."}</dd></div>
          </dl>
          <div className="mt-3 flex gap-2">
            <Button onClick={() => void accept(item)} disabled={working !== null}>Accept</Button>
            <Button variant="secondary" onClick={() => void decline(item)} disabled={working !== null}>Decline</Button>
          </div>
        </section>
      ))}
    </div>
  );
}
