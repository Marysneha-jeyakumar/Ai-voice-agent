import type { NextConfig } from "next";

// cacheComponents and partialPrefetching from the starter were switched off: this app
// is almost entirely signed-in, per-user data, which must never be cached or prerendered.
const nextConfig: NextConfig = {
  // A self-contained server for the Docker image (frontend/Dockerfile): .next/standalone holds only what
  // `node server.js` needs. It changes nothing about how `npm run dev` or `npm run build` behave.
  output: "standalone",
  // The earlier separate pages were merged into the dashboards; old links still work.
  async redirects() {
    return [
      { source: "/customer/profile", destination: "/customer", permanent: false },
      { source: "/employee/customers", destination: "/employee?tab=customers", permanent: false },
      { source: "/employee/customers/:id", destination: "/employee?tab=customers&lead=:id", permanent: false },
      { source: "/employee/appointments", destination: "/employee?tab=appointments", permanent: false },
      { source: "/employee/calls", destination: "/employee", permanent: false },
      { source: "/employee/calls/:id", destination: "/employee", permanent: false },
    ];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
