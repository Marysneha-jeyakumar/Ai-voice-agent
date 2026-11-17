import { ShieldAlert } from "lucide-react";

import { logout } from "@/app/actions";
import { Shell } from "@/components/nav";
import { SiteHeader } from "@/components/site-header";
import { Button, LinkButton } from "@/components/ui";

export const metadata = { title: "Not authorized" };

export default function Forbidden() {
  return (
    <>
      <SiteHeader />
      <main>
        <Shell>
          <div className="mx-auto max-w-md rounded-xl border border-slate-200 bg-white p-6 text-center shadow-sm">
            <ShieldAlert className="mx-auto size-10 text-amber-600" aria-hidden />
            <h1 className="mt-3 text-xl font-semibold">You are not authorized</h1>
            <p className="mt-2 text-sm text-slate-600">This area is for authorized TaskForce AI employees. Your account is signed in, but it is not on the employee list.</p>
            <div className="mt-5 flex justify-center gap-2">
              <LinkButton href="/customer" variant="secondary">My account</LinkButton>
              <form action={logout}><Button type="submit" variant="ghost">Log out</Button></form>
            </div>
          </div>
        </Shell>
      </main>
    </>
  );
}
