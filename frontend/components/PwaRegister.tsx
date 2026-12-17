"use client";
import { useEffect } from "react";
import { registerServiceWorker } from "@/lib/pwa";

// Registers the service worker once, so the site can be installed on a phone and receive alerts.
export default function PwaRegister() {
  useEffect(() => {
    if (process.env.NODE_ENV === "production") registerServiceWorker();
  }, []);
  return null;
}
