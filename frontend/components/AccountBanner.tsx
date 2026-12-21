"use client";
import { useEffect } from "react";
import { CONTROLS_EVENT } from "@/components/Controls";
import { api } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

type Banner = { source: "analysis" | "paper" | "signals" | "demo" | "real"; title: string; name: string | null; text: string; real: boolean };

const STYLE: Record<Banner["source"], string> = {
  analysis: "border-line bg-panel-2 text-muted",
  paper: "border-accent/30 bg-accent/10 text-accent-2",
  signals: "border-accent/30 bg-accent/10 text-accent-2",
  demo: "border-up/30 bg-up/10 text-up",
  real: "border-down bg-down text-white",
};

/** Shown at the top of every screen: which account and which kind of money is in use right now. */
export default function AccountBanner() {
  const s = usePolling(() => api<{ account?: Banner; real_unproven?: boolean }>("/api/system/status"), 15000, "", "status-banner");
  const refresh = s.refresh;
  useEffect(() => {
    window.addEventListener(CONTROLS_EVENT, refresh);
    return () => window.removeEventListener(CONTROLS_EVENT, refresh);
  }, [refresh]);
  const b = s.data?.account;
  if (!b) return null;
  return (
    <div role="status" className={`mb-4 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border px-3 py-2 text-sm font-medium ${STYLE[b.source]}`}>
      <span className={`h-2 w-2 rounded-full ${b.real ? "bg-white" : "bg-current"}`} aria-hidden />
      <span>{b.text}</span>
      {b.real && s.data?.real_unproven && <span className="text-xs font-normal opacity-90">· real money allowed before proof (your choice)</span>}
    </div>
  );
}
