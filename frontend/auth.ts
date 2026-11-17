import NextAuth from "next-auth";
import Google from "next-auth/providers/google";

import { parseAllowlist, resolveRole } from "@/lib/access";
import { backend } from "@/lib/backend";

// Website sign-in (Google, via Auth.js). Separate from the Google Calendar credentials.
// The role is decided here, on the server, on EVERY request from the verified email and the
// EMPLOYEE_EMAILS allowlist: removing someone from the list takes effect at once, and a
// browser can never choose its own role.
export const { handlers, auth, signIn, signOut } = NextAuth({
  providers: [Google],
  session: { strategy: "jwt", maxAge: 60 * 60 * 8 },
  pages: { signIn: "/login" },
  callbacks: {
    async signIn({ account, profile }) {
      // Only Google accounts whose email Google itself has verified.
      return account?.provider === "google" && profile?.email_verified === true && !!profile.email;
    },
    async jwt({ token, account, profile }) {
      if (account && profile) {
        token.email = profile.email?.toLowerCase();
        token.emailVerified = profile.email_verified === true;
        token.googleSub = profile.sub ?? undefined;
        token.name = profile.name;
      }

      token.role = resolveRole(token.email, token.emailVerified, parseAllowlist(process.env.EMPLOYEE_EMAILS)) ?? undefined;

      // The user id the voice agent will save on the calls this person starts.
      if (!token.userId && token.googleSub && token.email && token.emailVerified) {
        try {
          const result = await backend<{ user_id: string }>("POST", "/api/users/sync", {
            body: { google_sub: token.googleSub, email: token.email, name: token.name ?? undefined },
          });
          token.userId = result.user_id;
        } catch {
          /* The backend may be down: try again on the next request. */
        }
      }

      return token;
    },
    async session({ session, token }) {
      session.user.role = token.role;
      session.user.id = token.userId ?? "";
      return session;
    },
  },
});
