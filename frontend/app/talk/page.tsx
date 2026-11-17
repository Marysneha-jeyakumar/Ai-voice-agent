import { ShieldCheck } from "lucide-react";

import { Shell } from "@/components/nav";
import { SiteHeader } from "@/components/site-header";
import { VoiceAssistant } from "@/components/voice-assistant";
import { Card } from "@/components/ui";
import { getSession } from "@/lib/session";

export const metadata = { title: "Talk to us" };

export default async function TalkPage() {
  const session = await getSession();

  return (
    <>
      <SiteHeader />
      <main>
        <Shell>
          <h1 className="mb-1 text-2xl font-semibold text-slate-900">Talk to the TaskForce AI assistant</h1>
          <p className="mb-5 text-sm text-slate-600">You can use this without an account. Allow microphone access when your browser asks.</p>
          <div className="grid gap-4 lg:grid-cols-[2fr_1fr]">
            <VoiceAssistant signedIn={!!session?.user?.role} showTechnicalHints={process.env.NODE_ENV === "development"} />
            <Card title="Privacy">
              <p className="flex gap-2 text-sm text-slate-600">
                <ShieldCheck className="mt-0.5 size-4 shrink-0 text-accent" aria-hidden />
                <span>
                  Calls are not recorded. A short written summary of the call is kept for the TaskForce AI team. If you
                  prefer not, just tell the assistant. Details you give to book a demonstration are saved only after you confirm them.
                </span>
              </p>
            </Card>
          </div>
        </Shell>
      </main>
    </>
  );
}
