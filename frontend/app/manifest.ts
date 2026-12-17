import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/overview",
    name: "Forex AI",
    short_name: "Forex AI",
    description: "Forex market intelligence, paper trading and alerts, with independent risk controls.",
    start_url: "/overview",
    scope: "/",
    display: "standalone",
    orientation: "any",
    background_color: "#0a0a12",
    theme_color: "#0a0a12",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      { src: "/icons/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
