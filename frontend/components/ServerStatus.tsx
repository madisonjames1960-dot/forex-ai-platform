"use client";
import type { WakeState } from "@/lib/useServerWake";

// A small pill: "Getting Forex AI ready... 8s" until the back end answers, then "Ready".
export default function ServerStatus({ wake }: { wake: WakeState }) {
  if (wake.ready) {
    return (
      <span className="inline-flex items-center gap-2 rounded-full border border-up/30 bg-up/10 px-3 py-1 text-xs font-medium text-up">
        <span className="h-2 w-2 rounded-full bg-up shadow-[0_0_8px] shadow-up" /> Forex AI is ready
      </span>
    );
  }
  if (wake.down) {
    return (
      <span className="inline-flex items-center gap-2 rounded-full border border-amber-400/30 bg-amber-400/10 px-3 py-1 text-xs font-medium text-amber-300">
        <span className="h-2 w-2 rounded-full bg-amber-300" /> Forex AI is down for maintenance. Back soon, and your data is safe.
      </span>
    );
  }
  if (wake.failed) {
    return (
      <span className="inline-flex items-center gap-2 rounded-full border border-down/30 bg-down/10 px-3 py-1 text-xs font-medium text-down">
        <span className="h-2 w-2 rounded-full bg-down" /> Forex AI isn&apos;t answering. Check your internet and reload.
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-2 rounded-full border border-accent/30 bg-accent/10 px-3 py-1 text-xs font-medium text-accent-2" aria-live="polite">
      <span className="h-2 w-2 animate-pulse rounded-full bg-accent-2" />
      {wake.slow ? "Almost ready" : "Getting Forex AI ready"}{wake.seconds > 0 ? `... ${wake.seconds}s` : "..."}
    </span>
  );
}
