import { redirect } from "next/navigation";
import { Briefcase, User } from "lucide-react";

import { loginAs } from "@/app/actions";
import { Shell } from "@/components/nav";
import { SiteHeader } from "@/components/site-header";
import { Button, Card, ErrorMessage } from "@/components/ui";
import { authConfigured, getSession } from "@/lib/session";

export const metadata = { title: "Log in" };

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ role?: string; error?: string }> }) {
  const [{ role, error }, session] = await Promise.all([searchParams, getSession()]);

  const configured = authConfigured();

  if (session?.user?.role) redirect(session.user.role === "employee" ? "/employee" : "/customer");

  return (
    <>
      <SiteHeader />
      <main>
        <Shell>
          <h1 className="mb-1 text-2xl font-semibold text-slate-900">Log in</h1>
          <p className="mb-5 text-sm text-slate-600">Both use your Google account. You do not need to log in to talk to the assistant.</p>
          {!configured && (
            <div className="mb-4"><ErrorMessage>Sign-in is not set up yet. Fill in AUTH_SECRET, AUTH_GOOGLE_ID and AUTH_GOOGLE_SECRET in frontend/.env.local, then restart the site (see the README, Web application).</ErrorMessage></div>
          )}
          {error && <div className="mb-4"><ErrorMessage>Sign-in did not work. Use a Google account with a verified email and try again.</ErrorMessage></div>}
          <div className="grid gap-4 md:grid-cols-2">
            <Card title="Customer login" className={role === "customer" ? "ring-2 ring-accent" : ""}>
              <p className="mb-4 text-sm text-slate-600"><User className="mr-1 inline size-4" aria-hidden />See your booked demonstrations and start a new conversation.</p>
              <form action={loginAs.bind(null, "customer")}><Button type="submit" disabled={!configured}>Continue with Google</Button></form>
            </Card>
            <Card title="Employee login" className={role === "employee" ? "ring-2 ring-accent" : ""}>
              <p className="mb-4 text-sm text-slate-600"><Briefcase className="mr-1 inline size-4" aria-hidden />For authorized TaskForce AI staff only. Access is checked on our server.</p>
              <form action={loginAs.bind(null, "employee")}><Button type="submit" variant="secondary" disabled={!configured}>Continue with Google</Button></form>
            </Card>
          </div>
        </Shell>
      </main>
    </>
  );
}
