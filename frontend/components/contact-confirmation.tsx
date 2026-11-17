"use client";

import { useState } from "react";

import { Button, ErrorMessage, Field, Input } from "@/components/ui";
import { confirmPayload, initialChoice, validateForm, type EmailChoice, type FormErrors, type FormValues, type ShowPayload } from "@/lib/contact";

/**
 * "Confirm your contact details": shown inside the dashboard when the assistant asks for it.
 * Confirming here is not consent to store the details and not a booking.
 */
export function ContactConfirmation({
  request,
  onConfirm,
  onCancel,
}: {
  request: ShowPayload;
  /** Sends the answer to the assistant. Resolves with field errors if it was not accepted. */
  onConfirm: (payload: ReturnType<typeof confirmPayload>) => Promise<FormErrors | null>;
  onCancel: () => void;
}) {
  const [values, setValues] = useState<FormValues>({
    ...request.prefill,
    email_choice: initialChoice(request),
    details_correct: false,
  });
  const [errors, setErrors] = useState<FormErrors>({});
  const [busy, setBusy] = useState(false);
  const account = request.account_email;

  // Changing anything means the tick has to be given again.
  const change = (patch: Partial<FormValues>) => {
    setValues((current) => ({ ...current, ...patch, details_correct: false }));
    setErrors({});
  };

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const problems = validateForm(values, account);
    if (Object.keys(problems).length > 0) return setErrors(problems);

    setBusy(true);
    const failed = await onConfirm(confirmPayload(request.confirmation_id, values, account));
    setBusy(false);
    if (failed) setErrors(failed);
  }

  return (
    <section role="dialog" aria-labelledby="contact-title" aria-describedby="contact-description" className="rounded-xl border-2 border-accent bg-white p-4 shadow-sm">
      <h2 id="contact-title" className="text-base font-semibold text-slate-900">Confirm your contact details</h2>
      <p id="contact-description" className="mb-3 text-sm text-slate-600">Please check your information before booking your demonstration.</p>

      <form onSubmit={submit} noValidate className="grid gap-3">
        {errors.form && <ErrorMessage>{errors.form}</ErrorMessage>}

        <Field label="Full name">
          <Input value={values.full_name} onChange={(e) => change({ full_name: e.target.value })} autoComplete="name" aria-invalid={!!errors.full_name} />
          {errors.full_name && <span className="text-xs text-red-700">{errors.full_name}</span>}
        </Field>

        {account ? (
          <fieldset className="grid gap-2">
            <legend className="text-sm font-medium text-slate-700">Email for your meeting invitation</legend>
            {request.email_differs && <p className="text-xs text-amber-700">The email you said is different from your account email. Please choose which one to use.</p>}
            {(["account", "other"] as EmailChoice[]).map((choice) => (
              <label key={choice} className="flex items-start gap-2 text-sm text-slate-800">
                <input type="radio" name="email_choice" className="mt-1" checked={values.email_choice === choice} onChange={() => change({ email_choice: choice })} />
                <span>{choice === "account" ? <>My account email: <strong>{account}</strong></> : "Another email address"}</span>
              </label>
            ))}
            {values.email_choice === "other" && (
              <>
                <Input type="email" value={values.email} onChange={(e) => change({ email: e.target.value })} autoComplete="email" aria-label="Another email address" aria-invalid={!!errors.email} />
                <p className="text-xs text-slate-500">This address is only used for the invitation. It does not change your account.</p>
              </>
            )}
            {errors.email && <span className="text-xs text-red-700">{errors.email}</span>}
          </fieldset>
        ) : (
          <Field label="Email address">
            <Input type="email" value={values.email} onChange={(e) => change({ email: e.target.value })} autoComplete="email" aria-invalid={!!errors.email} />
            {errors.email && <span className="text-xs text-red-700">{errors.email}</span>}
          </Field>
        )}

        <Field label="Phone number" hint="Include the country code if it is not a Sri Lankan number.">
          <Input type="tel" value={values.phone} onChange={(e) => change({ phone: e.target.value })} autoComplete="tel" aria-invalid={!!errors.phone} />
          {errors.phone && <span className="text-xs text-red-700">{errors.phone}</span>}
        </Field>

        <Field label="Company name (optional)">
          <Input value={values.company_name} onChange={(e) => change({ company_name: e.target.value })} autoComplete="organization" />
        </Field>

        <label className="flex items-start gap-2 text-sm text-slate-800">
          <input type="checkbox" className="mt-1" checked={values.details_correct} onChange={(e) => setValues((c) => ({ ...c, details_correct: e.target.checked }))} />
          I confirm that my contact details are correct.
        </label>
        {errors.details_correct && <span className="-mt-2 text-xs text-red-700">{errors.details_correct}</span>}

        <div className="flex flex-wrap gap-2">
          <Button type="submit" loading={busy}>Confirm details</Button>
          <Button type="button" variant="secondary" onClick={onCancel} disabled={busy}>Cancel, back to the conversation</Button>
        </div>
      </form>
    </section>
  );
}
