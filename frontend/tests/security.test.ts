import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

// Static checks that protect the rules the site depends on.

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (["node_modules", ".next", "tests"].includes(name)) return [];
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

const sources = ["app", "components", "lib"].flatMap((dir) => files(dir)).filter((p) => /\.(ts|tsx)$/.test(p));
const text = (path: string) => readFileSync(path, "utf8");
const SECRETS = ["AGENT_API_KEY", "LIVEKIT_API_SECRET", "AUTH_SECRET", "AUTH_GOOGLE_SECRET", "ANTHROPIC", "RESEND", "DATABASE_URL"];

test("no code that runs in the browser touches a secret or the backend client", () => {
  const client = sources.filter((p) => /^\s*["']use client["']/.test(text(p)));
  assert.ok(client.length >= 3, "expected client components");

  for (const path of client) {
    const source = text(path);
    for (const secret of SECRETS) assert.equal(source.includes(secret), false, `${path} mentions ${secret}`);
    assert.equal(/from ["']@\/lib\/(backend|data|session)["']/.test(source), false, `${path} imports server-only code`);
    assert.equal(source.includes("process.env"), false, `${path} reads the environment`);
  }
});

test("no secret is published through NEXT_PUBLIC_ variables", () => {
  for (const path of [...sources, ".env.example"]) {
    const source = path === ".env.example" ? readFileSync(path, "utf8") : text(path);
    assert.equal(/NEXT_PUBLIC_\w*(SECRET|KEY|TOKEN|PASSWORD)/.test(source), false, path);
  }
});

test("server-only modules stay server-only", () => {
  for (const path of ["lib/backend.ts", "lib/data.ts", "lib/session.ts"]) assert.match(text(path), /import "server-only"/, path);
});

test("every employee data function checks the session first", () => {
  const source = text("lib/data.ts");
  const names = [...source.matchAll(/export async function (\w+)/g)].map((m) => m[1]);
  assert.ok(names.length >= 5, "expected the data functions");

  for (const name of names) {
    const start = source.indexOf(`export async function ${name}`);
    const body = source.slice(start, source.indexOf("\n}", start));
    const check = body.search(/await require(Employee|User)\(\)/);
    const firstBackendCall = body.search(/backend[<(]/);

    assert.ok(check >= 0, `${name} must check the session`);
    assert.ok(firstBackendCall < 0 || check < firstBackendCall, `${name} must check the session BEFORE calling the backend`);
  }
  for (const name of ["getStats", "getLeads", "getLead", "getAppointments"]) {
    const start = source.indexOf(`export async function ${name}`);
    assert.match(source.slice(start, source.indexOf("\n}", start)), /await requireEmployee\(\)/, `${name} must need an employee`);
  }
});

test("every server action re-checks that the caller is an employee", () => {
  const source = text("app/employee/actions.ts");
  const actions = [...source.matchAll(/export async function (\w+)\([^)]*\)[^{]*\{\s*(await \w+\(\);)/g)];

  assert.deepEqual(actions.map((a) => a[1]).sort(), [
    "acceptTransfer", "confirmHumanReady", "declineTransfer", "endHumanCall", "joinHumanCall", "pollTransfers", "retryNotification", "saveResolution", "sendHeartbeat", "setAvailability", "setMeetingStatus", "updateLead",
  ]);
  for (const [, name, first] of actions) assert.equal(first, "await requireEmployee();", name);
});

test("the customer portal never takes a user id from the browser", () => {
  const source = text("lib/data.ts");
  const portal = source.slice(source.indexOf("export async function getMyAppointments"));

  assert.match(portal, /session\.user\.id/);
  assert.equal(/getMyAppointments\(\s*\w+/.test(source), false, "getMyAppointments must take no arguments");
});

test("there is no generic backend proxy route", () => {
  const routes = sources.filter((p) => /[\\/]route\.ts$/.test(p)).map((p) => p.replaceAll("\\", "/"));

  assert.deepEqual(routes.sort(), ["app/api/auth/[...nextauth]/route.ts", "app/api/livekit/token/route.ts"]);
  assert.equal(text("lib/backend.ts").includes("export async function proxy"), false);
});

test("employee and customer roles come from the server, never from client input", () => {
  const auth = text("auth.ts");

  assert.match(auth, /resolveRole\(/);
  assert.match(auth, /email_verified === true/);
  for (const path of sources) assert.equal(/formData\.get\(["']role["']\)|searchParams\.get\(["']role["']\)/.test(text(path)), false, path);
});

test("the site has exactly the agreed pages and no duplicates", () => {
  const pages = files("app")
    .filter((p) => /[\\/]page\.tsx$/.test(p))
    .map((p) => p.replaceAll("\\", "/"))
    .sort();

  assert.deepEqual(pages, [
    "app/customer/appointments/page.tsx",
    "app/customer/page.tsx",
    "app/employee/page.tsx",
    "app/forbidden/page.tsx",
    "app/login/page.tsx",
    "app/page.tsx",
    "app/talk/page.tsx",
  ]);
});

test("the voice interface is one component, used by the guest and the customer pages", () => {
  const users = sources.filter((p) => text(p).includes("<VoiceAssistant")).map((p) => p.replaceAll("\\", "/")).sort();

  assert.deepEqual(users, ["app/customer/page.tsx", "app/talk/page.tsx"]);
});

test("old page addresses redirect to the merged dashboards", () => {
  const config = readFileSync("next.config.ts", "utf8");

  for (const source of ["/customer/profile", "/employee/customers", "/employee/appointments", "/employee/calls"]) {
    assert.ok(config.includes(`source: "${source}"`), source);
  }
  assert.equal(config.includes("tab=calls"), false, "the Call History tab is gone");
});

test("the navigation only links to pages that exist", () => {
  const known = ["/", "/talk", "/login", "/customer", "/customer/appointments", "/employee", "/forbidden"];
  const links = sources.flatMap((p) => [...text(p).matchAll(/href[=:] ?\{?["'`](\/[^"'`?{$]*)/g)].map((m) => m[1]));

  for (const href of new Set(links)) {
    if (href.startsWith("/api/") || href === "/employee/") continue;
    assert.ok(known.includes(href), `link to a page that does not exist: ${href}`);
  }
});

test("the employee dashboard is a single page with a Call History section (re-added by request)", () => {
  const page = text("app/employee/page.tsx");

  for (const piece of ["LeadsSection", "AppointmentsSection", "CallsSection", "Total customers", "Pending enquiries", "Confirmed demos", "Needs follow-up"]) {
    assert.ok(page.includes(piece), piece);
  }
  assert.ok(text("components/employee/tabs.tsx").includes("Call History"));
});

test("the call history is read server-side for employees only, and never by a browser component", () => {
  const data = text("lib/data.ts");
  for (const name of ["getCalls", "getCall", "getCallStats"]) {
    const start = data.indexOf(`export async function ${name}`);
    assert.ok(start >= 0, name);
    assert.match(data.slice(start, data.indexOf("\n}", start)), /await requireEmployee\(\)/, `${name} must need an employee`);
  }
  assert.equal(text("components/employee/calls-section.tsx").includes("use client"), false);
  // Details open by the call's UUID, never by its sequential number.
  assert.match(data, /getCall[\s\S]*uuid\(callId\)/);
});

test("the website records the call attempt itself, only after the checks, from the server session", () => {
  const route = text("app/api/livekit/token/route.ts");
  const limited = route.indexOf("rate_limited");
  const recorded = route.indexOf("recordCallAttempt({");

  assert.ok(limited >= 0 && recorded > limited, "a rate-limited request must leave no call record");
  assert.match(route, /recordCallAttempt\(\{ room, language: parseLanguage\(language\), userId \}\)/);
  assert.ok(route.indexOf("userId = session?.user?.id") >= 0, "the user id comes from the server session");
  const backendSource = text("lib/backend.ts");
  assert.match(backendSource, /status: "connecting"/);
  assert.equal(/userId.*(request|body)/.test(route.slice(route.indexOf("const session"), limited)), false);
});

test("the confirmation and booking cards only run in the browser and use no secrets", () => {
  for (const path of ["components/contact-confirmation.tsx", "components/booking-card.tsx", "components/voice-assistant.tsx"]) {
    const source = text(path);
    assert.match(source, /^\s*"use client"/, path);
    for (const secret of SECRETS) assert.equal(source.includes(secret), false, `${path} mentions ${secret}`);
  }
});

test("the assistant is only listened to when LiveKit says the caller is the agent", () => {
  const source = text("components/voice-assistant.tsx");

  assert.match(source, /ParticipantKind\.AGENT/);
  for (const method of ["contact.show", "booking.show"]) {
    const start = source.indexOf(`registerRpcMethod("${method}"`);
    assert.ok(start > 0 && source.slice(start, start + 220).includes("fromAgent"), method);
  }
});

test("only the server decides whether troubleshooting hints are shown; the browser code never reads the environment", () => {
  for (const path of ["app/talk/page.tsx", "app/customer/page.tsx"]) {
    assert.ok(text(path).includes('showTechnicalHints={process.env.NODE_ENV === "development"}'), path);
  }
  assert.equal(text("components/voice-assistant.tsx").includes("process.env"), false);
  assert.equal(text("lib/ringtone.ts").includes("process.env"), false);
});

test("there is no maximum call length (removed on purpose), and the assistant wait limit is separate", () => {
  for (const path of [...sources, ".env.example"]) {
    const source = path === ".env.example" ? readFileSync(path, "utf8") : text(path);
    assert.equal(/MAX_CALL_SECONDS|maxSeconds/.test(source), false, path);
  }
  const panel = text("components/voice-assistant.tsx");
  assert.equal(/maximum call length|left<\/p>/.test(panel), false);
  assert.match(panel, /setWaited\(\(seconds\) => seconds \+ 1\)/); // the 25-second wait and the ringtone still have a clock
});
