"use client";
import type { WakeState } from "@/lib/useServerWake";

// A small pill: "Waking up the server... 8s" until the server answers, then "Server ready".
export default function ServerStatus({ wake }: { wake: WakeState }) {
  if (wake.ready) {
    return (
      <span className="inline-flex items-center gap-2 rounded-full border border-up/30 bg-up/10 px-3 py-1 text-xs font-medium text-up">
        <span className="h-2 w-2 rounded-full bg-up shadow-[0_0_8px] shadow-up" /> Server ready
      </span>
    );
  }
  if (wake.failed) {
    return (
      <span className="inline-flex items-center gap-2 rounded-full border border-down/30 bg-down/10 px-3 py-1 text-xs font-medium text-down">
        <span className="h-2 w-2 rounded-full bg-down" /> The server did not answer. Check your internet and reload.
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-2 rounded-full border border-warn/30 bg-warn/10 px-3 py-1 text-xs font-medium text-warn" aria-live="polite">
      <span className="h-2 w-2 animate-pulse rounded-full bg-warn" /> Waking up the server{wake.seconds > 0 ? `... ${wake.seconds}s` : "..."}
    </span>
  );
}
