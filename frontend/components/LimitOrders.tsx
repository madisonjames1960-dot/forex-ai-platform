"use client";
import { useState } from "react";
import { Badge, Button, Card } from "@/components/ui";
import { api, ApiError, decimals } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

type LimitOrder = {
  id: number; strategy: string; instrument: string; direction: 1 | -1; units: number; entry: number; stop: number;
  target: number | null; risk_usd: number; status: "waiting" | "placed" | "filled" | "cancelled"; broker: string;
  active_from: string; expires_at: string; reason: string; end_reason: string | null; created_at: string;
};

const STATUS: Record<LimitOrder["status"], { text: string; tone: "warn" | "accent" | "up" | "muted" }> = {
  waiting: { text: "Waiting for its window", tone: "warn" },
  placed: { text: "At the broker", tone: "accent" },
  filled: { text: "Filled", tone: "up" },
  cancelled: { text: "Cancelled", tone: "muted" },
};

const time = (s: string) => new Date(s).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });

/** SLP limit orders: each one waits for price to come back to its zone, with its stop and target already attached. */
export function LimitOrdersCard() {
  const q = usePolling(() => api<{ items: LimitOrder[] }>("/api/limit-orders?limit=20"), 15000, "", "limit-orders");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const items = q.data?.items ?? [];
  if (!items.length) return null;

  const cancel = async (o: LimitOrder) => {
    if (!window.confirm(`Cancel the ${o.direction === 1 ? "buy" : "sell"} limit order on ${o.instrument.replace("_", "/")}?`)) return;
    setBusy(true);
    setMsg(null);
    try {
      await api(`/api/limit-orders/${o.id}/cancel`, { method: "POST" });
      setMsg({ ok: true, text: "Cancelled." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Request failed" });
    } finally {
      setBusy(false);
      q.refresh();
    }
  };

  return (
    <Card title="Limit orders">
      <p className="mb-2 text-sm text-muted">Orders that wait for price to come back to the zone (SLP). The stop and target go with each order.
        They are cancelled by themselves if the window ends, price reaches the target first, a candle closes beyond the zone, or the 4-hour trend changes.</p>
      {msg && <p className={`mb-2 text-sm ${msg.ok ? "text-up" : "text-down"}`}>{msg.text}</p>}
      <ul className="divide-y divide-line/60">
        {items.map((o) => {
          const dp = decimals(o.instrument);
          const s = STATUS[o.status];
          return (
            <li key={o.id} className="py-2 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className={o.direction === 1 ? "text-up" : "text-down"}>{o.direction === 1 ? "Buy limit" : "Sell limit"}</span>
                <span>{o.instrument.replace("_", "/")}</span>
                <span className="num">at {o.entry.toFixed(dp)}</span>
                <Badge tone={s.tone}>{s.text}</Badge>
                {(o.status === "waiting" || o.status === "placed") && (
                  <Button variant="ghost" className="ml-auto !px-3 !py-1 text-xs" disabled={busy} onClick={() => cancel(o)}>Cancel</Button>
                )}
              </div>
              <p className="num mt-0.5 text-xs text-muted">
                Stop {o.stop.toFixed(dp)}{o.target != null ? ` · target ${o.target.toFixed(dp)}` : ""} · risk ${o.risk_usd.toFixed(2)} ·
                window {time(o.active_from)} – {time(o.expires_at)} · {o.broker.replace("_", " ")}
              </p>
              {o.end_reason && <p className="mt-0.5 text-xs text-muted">{o.end_reason}</p>}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
