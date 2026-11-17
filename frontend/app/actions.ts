"use server";

import { redirect } from "next/navigation";

import { signIn, signOut } from "@/auth";
import { authConfigured } from "@/lib/session";

// Two entry points, one system: the role comes from the server, not from which button was used.
export async function loginAs(role: "customer" | "employee") {
  // Without a Google client id Google only shows an error page, so stay on our own page.
  if (!authConfigured()) redirect(`/login?role=${role}`);
  await signIn("google", { redirectTo: role === "employee" ? "/employee" : "/customer" });
}

export async function logout() {
  await signOut({ redirectTo: "/" });
}
