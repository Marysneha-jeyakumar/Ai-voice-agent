"use client";

import { useActionState } from "react";
import { RefreshCw } from "lucide-react";

import { retryNotification, type ActionState } from "@/app/employee/actions";
import { Button } from "@/components/ui";

export function RetryButton({ appointmentId }: { appointmentId: string }) {
  const [state, action, pending] = useActionState<ActionState, FormData>(retryNotification, { ok: false, message: "" });

  return (
    <form action={action} className="grid gap-1">
      <input type="hidden" name="appointment_id" value={appointmentId} />
      <Button type="submit" variant="secondary" loading={pending}><RefreshCw className="size-4" aria-hidden /> Retry team email</Button>
      {state.message && <p role="status" className={`text-xs ${state.ok ? "text-emerald-700" : "text-red-700"}`}>{state.message}</p>}
    </form>
  );
}
