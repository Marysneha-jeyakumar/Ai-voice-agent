import Link from "next/link";

export const TABS = [
  { id: "customers", label: "Customers and Leads" },
  { id: "appointments", label: "Appointments" },
  { id: "calls", label: "Call History" },
] as const;

export type TabId = (typeof TABS)[number]["id"];

export function parseTab(value: string | undefined): TabId {
  return TABS.some((tab) => tab.id === value) ? (value as TabId) : "customers";
}

/** Query string for a dashboard link. Empty values are left out. */
export function dashboardHref(params: Record<string, string | number | undefined>): string {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) if (value !== undefined && value !== "") query.set(name, String(value));
  return `/employee?${query}`;
}

export function Tabs({ active }: { active: TabId }) {
  return (
    <nav aria-label="Dashboard sections" className="mb-4 flex gap-1 overflow-x-auto border-b border-slate-200">
      {TABS.map((tab) => (
        <Link
          key={tab.id}
          href={dashboardHref({ tab: tab.id })}
          aria-current={tab.id === active ? "page" : undefined}
          className={`-mb-px whitespace-nowrap border-b-2 px-4 py-2 text-sm font-medium ${tab.id === active ? "border-brand text-brand" : "border-transparent text-slate-600 hover:text-slate-900"}`}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
