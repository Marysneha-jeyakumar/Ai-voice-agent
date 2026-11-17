// Who may open which page. Pure functions with no imports, so they are easy to test.
// Roles are decided ONLY on the server from a verified Google email and an allowlist
// (EMPLOYEE_EMAILS). A role sent by a browser is never read.

export type Role = "customer" | "employee";

export function parseAllowlist(raw: string | undefined): string[] {
  return (raw ?? "")
    .split(/[,;\s]+/)
    .map((email) => email.trim().toLowerCase())
    .filter((email) => email.includes("@"));
}

/** null when the identity is not verified: nobody gets a role without a verified email. */
export function resolveRole(
  email: string | null | undefined,
  emailVerified: boolean | undefined,
  allowlist: string[],
): Role | null {
  if (!email || emailVerified !== true) return null;
  return allowlist.includes(email.trim().toLowerCase()) ? "employee" : "customer";
}

/** Roles allowed on a path, or "public". Employees may also open the customer pages. */
export function rolesFor(pathname: string): Role[] | "public" {
  if (pathname === "/employee" || pathname.startsWith("/employee/")) return ["employee"];
  if (pathname === "/customer" || pathname.startsWith("/customer/")) return ["customer", "employee"];
  return "public";
}

export function canAccess(role: Role | null | undefined, pathname: string): boolean {
  const allowed = rolesFor(pathname);
  return allowed === "public" || (!!role && allowed.includes(role));
}

export const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
