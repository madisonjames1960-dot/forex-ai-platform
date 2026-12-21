"use client";
import { useEffect, useState } from "react";
import { api, ApiError, brokerInfo, ControlsState } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

export const CONTROLS_EVENT = "fx-controls-changed";

// Mode pill + emergency stop, shown on every screen.
export default function ControlsBar({ compact = false }: { compact?: boolean }) {
  const s = usePolling(() => api<{ mode: string; new_trades_enabled: boolean; emergency_stop: boolean; broker?: string }>("/api/system/status"), 10000, "", "status");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const refresh = s.refresh;
  useEffect(() => {
    // Other screens announce control changes (mode, new trades) so this bar never shows a stale state.
    window.addEventListener(CONTROLS_EVENT, refresh);
    return () => window.removeEventListener(CONTROLS_EVENT, refresh);
  }, [refresh]);
  const c = s.data as (ControlsState & { broker?: string }) | null;
  if (!c) return null;

  const toggleStop = async () => {
    const turnOn = !c.emergency_stop;
    const msg = turnOn
      ? "Turn ON the emergency stop? Every open trade will be closed at the current price, and no new trades will open until you release it and switch new trades back on. Any trade that can't close right away is retried every few minutes."
      : "Release the emergency stop? New trades stay OFF until you switch them on again.";
    if (!window.confirm(msg)) return;
    setBusy(true);
    setErr(null);
    try {
      const r = await api<{ failed?: { instrument: string; error: string }[] }>("/api/system/emergency-stop", { method: "POST", body: JSON.stringify({ on: turnOn }) });
      if (r.failed?.length) setErr(`Stop is ON. Still open, retrying: ${r.failed.map((f) => f.instrument.replace("_", "/")).join(", ")}`);
      window.dispatchEvent(new Event(CONTROLS_EVENT));
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Failed");
    } finally {
      setBusy(false);
    }
  };

  const bi = brokerInfo(c.broker);
  const mode = c.mode === "paper" ? (bi ? (bi.live ? "REAL MONEY" : `${bi.title} demo`) : c.broker === "signals" ? "Signals only" : "Paper trading") : c.mode === "live" ? "LIVE" : "Analysis only";
  return (
    <div className={compact ? "flex items-center gap-2" : "space-y-2"}>
      <div className={`flex items-center gap-1.5 text-xs ${compact ? "" : "rounded-lg border border-line px-2.5 py-1.5"}`}>
        <span className={`h-2 w-2 rounded-full ${c.emergency_stop ? "bg-down" : c.mode === "paper" && c.new_trades_enabled ? "bg-up" : "bg-muted/50"}`} />
        <span>{mode}</span>
        {!compact && <span className="text-muted">· {c.emergency_stop ? "STOPPED" : c.new_trades_enabled ? "new trades on" : "new trades off"}</span>}
      </div>
      <button onClick={toggleStop} disabled={busy}
        className={`rounded-lg px-2.5 py-1.5 text-xs font-semibold transition ${compact ? "" : "w-full"} ${c.emergency_stop ? "border border-down/50 text-down hover:bg-down/10" : "bg-down text-white hover:bg-red-500"}`}>
        {c.emergency_stop ? "Release stop" : compact ? "STOP" : "Emergency stop"}
      </button>
      {err && <p className="text-xs text-down">{err}</p>}
    </div>
  );
}
