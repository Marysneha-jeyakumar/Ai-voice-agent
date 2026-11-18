import { HumanSupport } from "@/components/employee/human-support";
import { CallsSection } from "@/components/employee/calls-section";
import { AppointmentsSection } from "@/components/employee/appointments-section";
import { LeadsSection } from "@/components/employee/leads-section";
import { Tabs, parseTab } from "@/components/employee/tabs";
import { ErrorMessage, PageHeader, StatCard } from "@/components/ui";
import { BackendError, describeBackendError } from "@/lib/backend";
import { getStats } from "@/lib/data";

export const metadata = { title: "Dashboard" };

type Params = Record<string, string | undefined>;

// The ONLY employee page: statistics on top, then one of three sections chosen with ?tab=
// (customers, appointments, calls).
// Details open inside the section (?lead= or ?call=), so refreshing keeps your place.
export default async function Dashboard({ searchParams }: { searchParams: Promise<Params> }) {
  const params = await searchParams;
  const tab = parseTab(params.tab);
  const page = Math.max(1, Number.parseInt(params.page ?? "1", 10) || 1);

  let stats;
  let problem = "";
  try {
    stats = await getStats();
  } catch (error) {
    if (!(error instanceof BackendError)) throw error;
    problem = describeBackendError(error);
  }

  return (
    <>
      <PageHeader title="Dashboard" text="Live numbers from the TaskForce AI database." />
      <HumanSupport />
      {stats ? (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatCard label="Total customers" value={stats.total_customers} />
          <StatCard label="Pending enquiries" value={stats.pending_enquiries} />
          <StatCard label="Confirmed demos" value={stats.confirmed_demonstrations} />
          <StatCard label="Needs follow-up" value={stats.needs_follow_up} />
        </div>
      ) : (
        <ErrorMessage>The statistics could not be loaded. {problem}</ErrorMessage>
      )}

      <div className="mt-8">
        <Tabs active={tab} />
        {tab === "customers" && <LeadsSection params={{ search: params.search ?? "", status: params.status ?? "", page, lead: params.lead }} />}
        {tab === "appointments" && <AppointmentsSection params={{ status: params.status ?? "", page }} />}
        {tab === "calls" && (
          <CallsSection
            params={{
              search: params.search,
              status: params.status,
              outcome: params.outcome,
              caller_type: params.caller_type,
              language: params.language,
              follow_up: params.follow_up,
              from: params.from,
              to: params.to,
              page,
              call: params.call,
            }}
          />
        )}
      </div>
    </>
  );
}
