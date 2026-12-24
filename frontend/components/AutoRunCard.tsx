"use client";
import { useState } from "react";
import { Badge, Button, Card, ErrorNote } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

type AutoRun = { on: boolean; minutes: number; runs_here: boolean; changed_at: string | null; changed_by: string | null;
  last_at: string | null; last_result: string | null };

const when = (d: string | null) => (d ? new Date(d).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "Never");

// The owner's Start/Stop switch: while on, the server trades every few minutes by itself, even with the site closed.
export default function AutoRunCard() {
  const s = usePolling(() => api<AutoRun>("/api/admin/auto-run"), 30000, "", "admin-auto-run");
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const d = s.data;

  const set = async (on: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await api<AutoRun>("/api/admin/auto-run", { method: "PUT", body: JSON.stringify({ on }) });
      setConfirming(false);
      s.refresh();
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "Something went wrong"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Automatic trading" right={d && <Badge tone={d.on ? "up" : "warn"}>{d.on ? "On" : "Off"}</Badge>}>
      {s.error && <ErrorNote error={s.error} />}
      {error && <ErrorNote error={error} />}
      {!d ? <p className="text-sm text-muted">Loading...</p> : (
        <div className="space-y-3 text-sm">
          <p className="text-muted">
            {d.on
              ? `On: every ${d.minutes} minutes Forex AI checks your account and your approved friends' accounts, finds trades and looks after open ones, even with this site closed.`
              : "Off: no new trades and no care for open trades (break-even, trailing stop, weekend close, daily loss limit). Open trades keep their stop-loss and target at the broker."}
          </p>
          <p className="text-xs text-muted">
            Each day it stays on uses about 24 of the 750 free server hours a month. Turned {d.on ? "on" : "off"} {when(d.changed_at)}.
            {d.on && ` Last round: ${when(d.last_at)}${d.last_result ? ` (${d.last_result})` : ""}.`}
          </p>
          {!d.runs_here ? (
            <p className="text-warn">This server can&apos;t run trading by itself.</p>
          ) : d.on ? (
            <Button variant="ghost" onClick={() => set(false)} disabled={busy}>{busy ? "Stopping..." : "Stop automatic trading"}</Button>
          ) : confirming ? (
            <div className="space-y-2 rounded-xl border border-warn/40 bg-warn/10 p-3">
              <p>This trades real money on accounts set to real money, yours and your friends&apos;, until you press Stop.</p>
              <div className="flex gap-2">
                <Button onClick={() => set(true)} disabled={busy}>{busy ? "Starting..." : "Yes, start"}</Button>
                <Button variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>Cancel</Button>
              </div>
            </div>
          ) : (
            <Button onClick={() => setConfirming(true)}>Start automatic trading</Button>
          )}
        </div>
      )}
    </Card>
  );
}
