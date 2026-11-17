import Link from "next/link";
import { LogOut } from "lucide-react";

import { logout } from "@/app/actions";
import { Brand } from "@/components/nav";
import { Button } from "@/components/ui";
import { getSession } from "@/lib/session";

export async function SiteHeader() {
  const session = await getSession();
  const role = session?.user?.role;

  return (
    <header className="border-b border-slate-200 bg-white">
      <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
        <Brand />
        <nav aria-label="Site" className="flex flex-wrap items-center gap-2 text-sm font-medium">
          <Link href="/talk" className="rounded-lg px-3 py-2 text-slate-700 hover:bg-slate-100">Talk to us</Link>
          {role ? (
            <>
              <Link href={role === "employee" ? "/employee" : "/customer"} className="rounded-lg px-3 py-2 text-slate-700 hover:bg-slate-100">
                {role === "employee" ? "Dashboard" : "My account"}
              </Link>
              <form action={logout}>
                <Button variant="secondary" type="submit"><LogOut className="size-4" aria-hidden /> Log out</Button>
              </form>
            </>
          ) : (
            <>
              <Link href="/login?role=customer" className="rounded-lg px-3 py-2 text-slate-700 hover:bg-slate-100">Customer login</Link>
              <Link href="/login?role=employee" className="rounded-lg px-3 py-2 text-slate-700 hover:bg-slate-100">Employee login</Link>
            </>
          )}
        </nav>
      </div>
    </header>
  );
}
