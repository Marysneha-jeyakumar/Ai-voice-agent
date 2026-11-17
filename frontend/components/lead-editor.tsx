"use client";

import { useActionState } from "react";

import { updateLead, type ActionState } from "@/app/employee/actions";
import { Button, Field, Select, Textarea } from "@/components/ui";

const CHOICES = [
  ["pending", "Pending"],
  ["approved", "Approved"],
  ["follow_up", "Needs follow-up"],
  ["completed", "Completed"],
  ["closed", "Closed"],
];

// "Demo booked" is not a choice: it appears by itself when a real appointment is confirmed.
export function LeadEditor({ leadId, status, notes }: { leadId: string; status: string; notes: string }) {
  const [state, action, pending] = useActionState<ActionState, FormData>(updateLead, { ok: false, message: "" });
  const current = CHOICES.some(([value]) => value === status) ? status : "";

  return (
    <form action={action} className="grid gap-4">
      <input type="hidden" name="lead_id" value={leadId} />
      <Field label="Status of this enquiry" hint={status === "demo_booked" ? "A demonstration is booked, so this shows as Demo booked unless you choose Needs follow-up, Completed or Closed." : undefined}>
        <Select name="status" defaultValue={current}>
          {current === "" && <option value="">Demo booked (automatic)</option>}
          {CHOICES.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
        </Select>
      </Field>
      <Field label="Internal notes" hint="Only employees see this. It does not change what the customer said.">
        <Textarea name="employee_notes" defaultValue={notes} maxLength={2000} />
      </Field>
      <div className="flex items-center gap-3">
        <Button type="submit" loading={pending}>Save</Button>
        {state.message && <p role="status" className={`text-sm ${state.ok ? "text-emerald-700" : "text-red-700"}`}>{state.message}</p>}
      </div>
    </form>
  );
}
