import { Mic, CalendarCheck, Languages } from "lucide-react";

import { SiteHeader } from "@/components/site-header";
import { Card, LinkButton } from "@/components/ui";
import { Shell } from "@/components/nav";

export default function Home() {
  return (
    <>
      <SiteHeader />
      <main>
        <Shell>
          <section className="py-10 text-center sm:py-16">
            <h1 className="text-3xl font-semibold text-brand sm:text-5xl">Talk to the TaskForce AI assistant</h1>
            <p className="mx-auto mt-4 max-w-2xl text-slate-600">
              Ask about our AI voice agents and automation services, and book a product demonstration, by voice, in
              English, Tamil or Sinhala. No account needed.
            </p>
            <div className="mt-6 flex flex-wrap justify-center gap-3">
              <LinkButton href="/talk"><Mic className="size-4" aria-hidden /> Start a voice conversation</LinkButton>
              <LinkButton href="/login?role=customer" variant="secondary">Customer login</LinkButton>
            </div>
          </section>
          <div className="grid gap-4 sm:grid-cols-3">
            <Card title="Speak naturally"><p className="flex gap-2 text-sm text-slate-600"><Languages className="mt-0.5 size-4 shrink-0" aria-hidden />English, Tamil and Sinhala.</p></Card>
            <Card title="Get answers"><p className="flex gap-2 text-sm text-slate-600"><Mic className="mt-0.5 size-4 shrink-0" aria-hidden />Ask about our services and how we work.</p></Card>
            <Card title="Book a demo"><p className="flex gap-2 text-sm text-slate-600"><CalendarCheck className="mt-0.5 size-4 shrink-0" aria-hidden />Pick a time and get a Google Meet invitation by email.</p></Card>
          </div>
        </Shell>
      </main>
    </>
  );
}
