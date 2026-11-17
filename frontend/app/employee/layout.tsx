import { LogOut } from "lucide-react";

import { logout } from "@/app/actions";
import { Brand } from "@/components/nav";
import { Button } from "@/components/ui";
import { requireEmployee } from "@/lib/session";

export default async function EmployeeLayout({ children }: { children: React.ReactNode }) {
  const session = await requireEmployee();

  return (
    <>
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex w-full max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Brand href="/employee" />
          <div className="flex flex-wrap items-center gap-3">
            <span className="hidden text-sm text-slate-500 sm:inline">{session.user.email}</span>
            <form action={logout}><Button variant="secondary" type="submit"><LogOut className="size-4" aria-hidden /> Log out</Button></form>
          </div>
        </div>
      </header>
      <main><div className="mx-auto w-full max-w-7xl px-4 py-6 sm:px-6">{children}</div></main>
    </>
  );
}
