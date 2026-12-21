"use client";
import { useState } from "react";
import { Badge, Button, Card } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

type Suggestion = { id: number; position_id: number; status: "pending" | "approved" | "rejected" | "failed" | "expired";
  old_stop: number; new_stop: number; reason: string; source: string; note: string | null; created_at: string; expires_at: string;
  pair: string | null; side: "Buy" | "Sell" | null };

/** Stop-loss changes the AI suggested. Nothing changes until you tap Approve; the stop rules check it again then. */
export function StopSuggestionsCard() {
  const q = usePolling(() => api<{ items: Suggestion[] }>("/api/stop-suggestions?limit=6"), 20000, "", "stop-suggestions");
  const [busy, setBusy] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const items = q.data?.items ?? [];
  if (items.length === 0) return null;
  const decide = async (id: number, what: "approve" | "reject") => {
    setBusy(id); setErr(null);
    try { await api(`/api/stop-suggestions/${id}/${what}`, { method: "POST" }); }
    catch (e) { setErr(e instanceof ApiError ? e.message : "Request failed"); }
    finally { setBusy(null); q.refresh(); }
  };
  return (
    <Card title="Stop changes to approve">
      <p className="mb-3 text-sm text-muted">The AI may only suggest moving a stop to less risk. Nothing changes until you approve, and the stop rules are checked again on a fresh price.</p>
      <ul className="space-y-2">
        {items.map((s) => (
          <li key={s.id} className={`rounded-xl border p-3 text-sm ${s.status === "pending" ? "border-accent bg-accent/5" : "border-line bg-panel-2"}`}>
            <div className="flex flex-wrap items-center gap-2">
              <span className={s.side === "Buy" ? "text-up" : "text-down"}>{s.side} {s.pair}</span>
              <span className="num">stop {s.old_stop} → <b>{s.new_stop}</b></span>
              <Badge tone={s.status === "pending" ? "accent" : s.status === "approved" ? "up" : s.status === "failed" ? "warn" : "muted"}>{s.status}</Badge>
            </div>
            {s.reason && <p className="mt-1 text-xs text-muted">Why: {s.reason}</p>}
            {s.status === "pending" ? (
              <div className="mt-2 flex items-center gap-2">
                <Button className="!px-4 !py-1.5 text-xs" disabled={busy === s.id} onClick={() => decide(s.id, "approve")}>Approve</Button>
                <Button variant="ghost" className="!px-4 !py-1.5 text-xs" disabled={busy === s.id} onClick={() => decide(s.id, "reject")}>Reject</Button>
                <span className="text-[11px] text-muted">Open until {new Date(s.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
              </div>
            ) : s.note && <p className="mt-1 text-xs text-muted">{s.note}</p>}
          </li>
        ))}
      </ul>
      {err && <p className="mt-2 text-xs text-down">{err}</p>}
    </Card>
  );
}
