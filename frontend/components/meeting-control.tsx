"use client";

import { useActionState } from "react";
import { Check, RotateCcw, X } from "lucide-react";

import { setMeetingStatus, type ActionState } from "@/app/employee/actions";
import { Button, StatusBadge } from "@/components/ui";

const LABELS: Record<string, string> = { scheduled: "Not marked yet", done: "Meeting done", not_done: "Not done" };

/** Shows whether the meeting was held and lets an employee record it by hand. */
export function MeetingControl({
  appointmentId,
  meetingStatus,
  markedAt,
  started,
  confirmed,
}: {
  appointmentId: string;
  meetingStatus: string;
  markedAt: string | null;
  /** True once the meeting's start time has passed (decided on the server). */
  started: boolean;
  confirmed: boolean;
}) {
  const [state, action, pending] = useActionState<ActionState, FormData>(setMeetingStatus, { ok: false, message: "" });

  return (
    <form action={action} className="grid gap-1.5">
      <input type="hidden" name="appointment_id" value={appointmentId} />
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge status={meetingStatus} text={LABELS[meetingStatus] ?? meetingStatus} />
        {markedAt && <span className="text-xs text-slate-500">{new Date(markedAt).toLocaleString("en-GB", { timeZone: "Asia/Colombo", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false })}</span>}
      </div>
      {confirmed && meetingStatus === "scheduled" && (started ? (
        <div className="flex flex-wrap gap-2">
          <Button type="submit" name="meeting_status" value="done" variant="secondary" loading={pending} className="min-h-8 px-3 py-1 text-xs"><Check className="size-3.5" aria-hidden /> Mark done</Button>
          <Button type="submit" name="meeting_status" value="not_done" variant="secondary" loading={pending} className="min-h-8 px-3 py-1 text-xs"><X className="size-3.5" aria-hidden /> Mark not done</Button>
        </div>
      ) : <p className="text-xs text-slate-500">Can be marked after the meeting starts.</p>)}
      {confirmed && meetingStatus !== "scheduled" && (
        <div><Button type="submit" name="meeting_status" value="scheduled" variant="ghost" loading={pending} className="min-h-8 px-2 py-1 text-xs"><RotateCcw className="size-3.5" aria-hidden /> Undo</Button></div>
      )}
      {state.message && <p role="status" className={`text-xs ${state.ok ? "text-emerald-700" : "text-red-700"}`}>{state.message}</p>}
    </form>
  );
}
