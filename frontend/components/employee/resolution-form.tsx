"use client";

import { useActionState } from "react";

import { saveResolution, type ActionState } from "@/app/employee/actions";
import { Button, Field, Input, Select, Textarea } from "@/components/ui";
import { RESOLUTION_LABELS } from "@/lib/format";

// The assigned employee's notes after a human conversation. Optional: ending a call never needs them, and
// they can be added or changed later. Saved by the backend only for the employee who took the call.
export function ResolutionForm({ transferId, status, summary, nextAction }: { transferId: string; status: string | null; summary: string | null; nextAction: string | null }) {
  const [state, action, pending] = useActionState<ActionState, FormData>(saveResolution, { ok: false, message: "" });

  return (
    <form action={action} className="grid gap-3">
      <input type="hidden" name="transfer_id" value={transferId} />
      <Field label="How did the call end?">
        <Select name="status" defaultValue={status ?? "resolved"}>
          {Object.entries(RESOLUTION_LABELS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
        </Select>
      </Field>
      <Field label="Short summary" hint="Written by you. Not the AI summary, and not a transcript.">
        <Textarea name="summary" defaultValue={summary ?? ""} maxLength={2000} />
      </Field>
      <Field label="Next action (optional)">
        <Input name="next_action" defaultValue={nextAction ?? ""} maxLength={500} />
      </Field>
      <div className="flex items-center gap-3">
        <Button type="submit" loading={pending}>Save notes</Button>
        {state.message && <p role="status" className={`text-sm ${state.ok ? "text-emerald-700" : "text-red-700"}`}>{state.message}</p>}
      </div>
    </form>
  );
}
