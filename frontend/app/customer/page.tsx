import { ShieldCheck } from "lucide-react";

import { PageHeader, Card } from "@/components/ui";
import { VoiceAssistant } from "@/components/voice-assistant";
import { getSession } from "@/lib/session";

export const metadata = { title: "Dashboard" };

// The customer dashboard IS the voice assistant (the same component guests use on /talk).
export default async function CustomerDashboard() {
  const session = await getSession();

  return (
    <>
      <PageHeader title={`Welcome${session?.user?.name ? `, ${session.user.name}` : ""}`} text="Talk to the TaskForce AI assistant. Demonstrations you book here appear under My Appointments." />
      <div className="grid gap-4 lg:grid-cols-[2fr_1fr]">
        <VoiceAssistant signedIn showTechnicalHints={process.env.NODE_ENV === "development"} />
        <Card title="Privacy">
          <p className="flex gap-2 text-sm text-slate-600">
            <ShieldCheck className="mt-0.5 size-4 shrink-0 text-accent" aria-hidden />
            <span>Calls are not recorded. A short written summary of the call is kept for the TaskForce AI team. If you prefer not, just tell the assistant. Details you give to book a demonstration are saved only after you confirm them.</span>
          </p>
        </Card>
      </div>
    </>
  );
}
