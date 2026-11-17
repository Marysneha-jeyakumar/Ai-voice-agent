"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { CalendarDays, LayoutDashboard, Phone, Users } from "lucide-react";
import type { ReactNode } from "react";

const ICONS = { overview: LayoutDashboard, customers: Users, appointments: CalendarDays, calls: Phone };

export interface NavItem {
  href: string;
  label: string;
  icon?: keyof typeof ICONS;
}

/** Highlights the current page. Highlighting is not security: the pages check access themselves. */
export function NavLinks({ items, vertical }: { items: NavItem[]; vertical?: boolean }) {
  const pathname = usePathname();

  return (
    <nav aria-label="Main" className={vertical ? "flex gap-1 overflow-x-auto md:flex-col" : "flex gap-1 overflow-x-auto"}>
      {items.map((item) => {
        const Icon = item.icon ? ICONS[item.icon] : null;
        const active = item.href === pathname || (item.href.split("/").length > 2 && pathname.startsWith(item.href));
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={`flex items-center gap-2 whitespace-nowrap rounded-lg px-3 py-2 text-sm font-medium ${active ? "bg-brand text-white" : "text-slate-700 hover:bg-slate-100"}`}
          >
            {Icon && <Icon className="size-4" aria-hidden />}
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}

export function Brand({ href = "/" }: { href?: string }) {
  return (
    <Link href={href} className="flex items-center gap-2 font-semibold text-brand">
      <span aria-hidden className="grid size-8 place-items-center rounded-lg bg-brand text-sm font-bold text-white">TF</span>
      TaskForce AI
    </Link>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  return <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-6">{children}</div>;
}
