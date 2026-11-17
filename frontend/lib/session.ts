import "server-only";

import { redirect } from "next/navigation";

import { auth } from "@/auth";

// Checked on the server at the start of every protected page, data call and action.
// Hiding a link or redirecting in the browser is not security; these checks are.

/** Whether website sign-in has been set up (see .env.example). */
export function authConfigured(): boolean {
  return Boolean(process.env.AUTH_SECRET && process.env.AUTH_GOOGLE_ID && process.env.AUTH_GOOGLE_SECRET);
}

/**
 * The current session, or null for a visitor who is not signed in. If sign-in is not set up
 * yet, public pages keep working (as signed out) instead of crashing; protected pages still
 * send the visitor to /login, so nothing becomes reachable by accident.
 */
export async function getSession() {
  if (!authConfigured()) return null;
  return auth();
}

export async function requireUser() {
  const session = await getSession();
  if (!session?.user?.role) redirect("/login?role=customer");
  return session;
}

export async function requireEmployee() {
  const session = await getSession();
  if (!session?.user?.role) redirect("/login?role=employee");
  if (session.user.role !== "employee") redirect("/forbidden");
  return session;
}
