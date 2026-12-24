import type { NextConfig } from "next";

// The browser only talks to this website. Requests to /api/... are forwarded to the backend at API_ORIGIN
// (the forex-ai-api Vercel project). Locally it defaults to the FastAPI dev server.
const apiOrigin = (process.env.API_ORIGIN || (process.env.VERCEL ? "" : "http://localhost:8000")).replace(/\/$/, "");
if (!apiOrigin) {
  throw new Error("API_ORIGIN is not set. Add it to this Vercel project: the backend's address, e.g. https://forex-ai-api.vercel.app");
}

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${apiOrigin}/api/:path*` },
      // The free Forex Factory weekly calendar, relayed for the back end when the feed turns its address away.
      { source: "/feeds/ff-week.json", destination: "https://nfs.faireconomy.media/ff_calendar_thisweek.json" },
    ];
  },
  async headers() {
    return [
      {
        // The service worker must always be fresh, so app updates reach installed phones.
        source: "/sw.js",
        headers: [
          { key: "Cache-Control", value: "no-cache, no-store, must-revalidate" },
          { key: "Content-Type", value: "application/javascript; charset=utf-8" },
        ],
      },
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
        ],
      },
    ];
  },
};

export default nextConfig;
