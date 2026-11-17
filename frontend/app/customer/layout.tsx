import { LogOut } from "lucide-react";

import { logout } from "@/app/actions";
import { Brand, NavLinks, Shell } from "@/components/nav";
import { Button } from "@/components/ui";
import { requireUser } from "@/lib/session";

export default async function CustomerLayout({ children }: { children: React.ReactNode }) {
  const session = await requireUser();

  return (
    <>
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Brand href="/customer" />
          <div className="flex flex-wrap items-center gap-2">
            <span className="hidden text-sm text-slate-500 md:inline">{session.user.email}</span>
            <NavLinks items={[{ href: "/customer", label: "Dashboard" }, { href: "/customer/appointments", label: "My Appointments" }]} />
            <form action={logout}><Button variant="secondary" type="submit"><LogOut className="size-4" aria-hidden /> Log out</Button></form>
          </div>
        </div>
      </header>
      <main><Shell>{children}</Shell></main>
    </>
  );
}
