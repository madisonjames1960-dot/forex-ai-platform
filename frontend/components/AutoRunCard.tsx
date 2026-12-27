"use client";
import { useState } from "react";
import { Badge, Button } from "@/components/ui";
import { api, ApiError } from "@/lib/api";

export type RunnerInfo = { last_seen: string | null; seconds_ago: number | null; running: boolean; message: string | null;
  auto_run_on?: boolean; auto_run_available?: boolean; auto_run_minutes?: number; auto_run_locked?: boolean };

// Your own Start/Stop switch: while on, the server checks your account every few minutes by itself, even with the
// site closed. It changes only your account; each person starts and stops their own.
export default function AutoRunCard({ runner, onChange, onRunOnce, busyOutside }: {
  runner: RunnerInfo; onChange: () => void; onRunOnce: () => void; busyOutside: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const on = !!runner.auto_run_on;
  const mins = runner.auto_run_minutes ?? 5;

  const set = async (want: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await api("/api/trading/auto-run", { method: "PUT", body: JSON.stringify({ on: want }) });
      setConfirming(false);
      onChange();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  const last = runner.seconds_ago == null ? "No check yet."
    : runner.seconds_ago < 120 ? `Last check ${runner.seconds_ago}s ago.` : `Last check ${Math.round(runner.seconds_ago / 60)} min ago.`;

  return (
    <div className={`rounded-xl border p-3 text-sm ${on ? "border-up/30 bg-up/10" : "border-line bg-panel"}`}>
      <div className="flex items-center justify-between gap-3">
        <p className="font-medium">Automatic trading</p>
        <Badge tone={on ? "up" : "muted"}>{on ? "On" : "Off"}</Badge>
      </div>
      <p className="mt-1 text-muted">
        {on
          ? `Every ${mins} minutes Forex AI checks your account, finds trades and looks after open ones, even with this site closed. ${last}`
          : "Off: no new trades, and open trades only keep their stop-loss and target at the broker (no break-even, trailing stop, weekend close or daily loss limit)."}
      </p>
      {runner.message && runner.message !== "OK" && <p className="mt-1 text-xs text-muted">Last note: {runner.message}</p>}
      {error && <p className="mt-2 text-xs text-down">{error}</p>}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {runner.auto_run_locked && !on ? (
          <p className="text-xs text-warn">Trading is manual for now: automatic trading is off until the owner approves it. Use &quot;Run one check now&quot; when you want Forex AI to check your account.</p>
        ) : runner.auto_run_available === false ? (
          <p className="text-xs text-warn">This server can&apos;t run trading by itself.</p>
        ) : on ? (
          <Button variant="ghost" onClick={() => set(false)} disabled={busy}>{busy ? "Stopping..." : "Stop automatic trading"}</Button>
        ) : confirming ? (
          <div className="w-full space-y-2 rounded-xl border border-warn/40 bg-warn/10 p-3">
            <p>This trades your account the way your settings allow (real money too, if you switched it on) until you press Stop.</p>
            <div className="flex gap-2">
              <Button onClick={() => set(true)} disabled={busy}>{busy ? "Starting..." : "Yes, start"}</Button>
              <Button variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>Cancel</Button>
            </div>
          </div>
        ) : (
          <Button onClick={() => setConfirming(true)}>Start automatic trading</Button>
        )}
        <button disabled={busyOutside} onClick={onRunOnce} className="text-xs text-accent-2 underline disabled:opacity-50">Run one check now</button>
      </div>
    </div>
  );
}
