"use client";
import { useState } from "react";
import { VerdictBadge } from "@/components/lab";
import { Badge, Button, Card } from "@/components/ui";
import { api, ApiError, Verdict, WatchItem, WatchList, WatchStage } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const usd = (x: number) => `$${x.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

const STAGE: Record<WatchStage, { label: string; tone: "up" | "down" | "warn" | "accent" | "muted" }> = {
  candidate: { label: "Validated trade candidate", tone: "up" },
  rejected: { label: "Rejected opportunity", tone: "down" },
  almost: { label: "Almost complete", tone: "accent" },
  developing: { label: "Developing", tone: "muted" },
  invalidated: { label: "Invalidated", tone: "warn" },
  none: { label: "No setup", tone: "muted" },
  no_data: { label: "No usable data", tone: "warn" },
};
const FILTERS: WatchStage[] = ["candidate", "rejected", "almost", "developing", "invalidated"];

function Item({ it }: { it: WatchItem }) {
  const [open, setOpen] = useState(it.stage === "candidate" || it.stage === "rejected");
  const st = STAGE[it.stage] ?? STAGE.none;
  const side = it.direction === "buy" ? "Buy" : it.direction === "sell" ? "Sell" : "";
  const m = it.market;
  return (
    <div className="rounded-xl border border-line bg-panel-2 p-3 text-sm">
      <button className="w-full text-left" onClick={() => setOpen(!open)}>
        <div className="flex flex-wrap items-center gap-2">
          <span className={`font-semibold ${it.direction === "buy" ? "text-up" : it.direction === "sell" ? "text-down" : ""}`}>{side} {it.pair}</span>
          <span className="text-xs text-muted">{it.strategy_name} · {it.timeframe === "M15" ? "15-min" : "1-hour"}</span>
          <Badge tone={st.tone}>{st.label}</Badge>
          {it.switched_on ? <Badge tone="accent">Switched on</Badge> : <Badge tone="muted">Watch only</Badge>}
          {it.lab_verdict && ["promising", "weak", "rejected", "insufficient_trades"].includes(it.lab_verdict) ? <VerdictBadge v={it.lab_verdict as Verdict} /> : <Badge tone="muted">Lab: not tested</Badge>}
        </div>
        {it.total > 0 && (
          <div className="mt-2 flex items-center gap-2">
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-line"><div className="h-full bg-accent" style={{ width: `${it.score}%` }} /></div>
            <span className="num whitespace-nowrap text-xs">{it.met} of {it.total} rules met</span>
          </div>)}
        <p className="mt-1 text-xs text-muted">{it.stage_note || it.summary}</p>
      </button>
      {open && (
        <div className="mt-2 space-y-2 border-t border-line pt-2 text-xs">
          {it.conditions.length > 0 && (
            <ul className="space-y-0.5">
              {it.conditions.map((c) => (
                <li key={c.name}><span className={c.met ? "text-up" : "text-muted"}>{c.met ? "✓" : "○"}</span> {c.name}
                  {c.detail && <span className="text-muted"> · {c.detail}</span>}</li>))}
            </ul>)}
          <p className="text-muted">Market ({it.timeframe === "M15" ? "15-min" : "1-hour"}): <b>{m.label ?? "unknown"}</b>
            {m.adx != null && <> · ADX {m.adx}</>}{m.volatility && <> · volatility {m.volatility}</>}
            {m.support != null && <> · support {m.support}</>}{m.resistance != null && <> · resistance {m.resistance}</>}
            {m.timeframes?.bias && <> · daily {m.timeframes.bias.D ?? "?"}, 4-hour {m.timeframes.bias.H4 ?? "?"}, 1-hour {m.timeframes.bias.H1 ?? "?"}</>}</p>
          {it.invalidation && <p className="text-muted">Wrong if: {it.invalidation}</p>}
          {it.check && (
            <div className={`rounded-lg border p-2 ${it.check.failed.some((f) => !PERMISSION.has(f.name)) ? "border-down/40" : "border-up/40"}`}>
              <p className="font-medium">Trade check (nothing sent)</p>
              <div className="num mt-1 grid grid-cols-2 gap-x-3 gap-y-0.5">
                <span>{it.check.direction === "buy" ? "BUY" : "SELL"} {it.check.limit ? "limit at" : "at about"} <b>{it.check.entry}</b></span>
                <span>Stop <b className="text-down">{it.check.stop}</b></span>
                <span>Target <b className="text-up">{it.check.target ?? "none"}</b></span>
                <span>Risk <b>{usd(it.check.risk_usd)}</b> ({it.check.risk_pct}%)</span>
              </div>
              <p className="mt-1">{it.check.passed} checks passed.</p>
              {it.check.failed.map((f) => <p key={f.name} className={PERMISSION.has(f.name) ? "text-muted" : "text-down"}>✕ {f.name}: {f.detail}</p>)}
            </div>)}
          {!it.data_ok && <p className="text-warn">{it.data_note}</p>}
          <p className="text-muted">Checked {new Date(it.updated_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.
            {!it.switched_on && " Watching only: switch this strategy on for this pair (Lab or by your choice) before it can trade."}</p>
        </div>)}
    </div>
  );
}
const PERMISSION = new Set(["Strategy switched on", "Instrument switched on", "Mode", "New trades", "Demo record"]);

/** Every strategy on every supported instrument, sorted into stages. Detection only: trades still need the strategy
 *  switched on, every risk check, and your Approve. */
export function WatchlistCard() {
  const q = usePolling(() => api<WatchList>("/api/watchlist"), 60000, "", "watchlist");
  const [show, setShow] = useState<WatchStage[]>(["candidate", "rejected", "almost"]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const d = q.data;
  const scan = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ assessed?: number; ready?: number; skipped?: string }>("/api/watchlist/scan", { method: "POST" }, 120000);
      setMsg(r.skipped ? r.skipped : `Checked ${r.assessed} strategy-pair combinations; ${r.ready} with every entry rule met.`);
    } catch (e) { setMsg(e instanceof ApiError ? e.message : "Request failed"); } finally { setBusy(false); q.refresh(); }
  };
  const items = (d?.items ?? []).filter((i) => show.includes(i.stage));
  return (
    <Card title="Opportunity watchlist" right={<Button variant="ghost" className="!px-3 !py-1.5 text-xs" disabled={busy} onClick={scan}>{busy ? "Scanning…" : "Scan now"}</Button>}>
      <p className="mb-2 text-sm text-muted">
        Every strategy on every instrument with prices ({d?.instruments.length ?? "…"}), refreshed when you press Scan now. The bar shows how many of
        the strategy&apos;s own entry rules are met. <b>It is not a chance of winning.</b> Watching is not permission: only switched-on
        strategies trade, and every trade waits for your Approve.
      </p>
      {d && (
        <div className="mb-3 flex flex-wrap gap-1.5">
          {FILTERS.map((s) => (
            <button key={s} onClick={() => setShow(show.includes(s) ? show.filter((x) => x !== s) : [...show, s])}
              className={`rounded-full border px-2 py-0.5 text-xs ${show.includes(s) ? "border-accent bg-accent/10" : "border-line text-muted"}`}>
              {STAGE[s].label} ({d.counts[s] ?? 0})
            </button>))}
          <span className="px-1 py-0.5 text-xs text-muted">No setup {d.counts.none ?? 0} · no data {d.counts.no_data ?? 0}</span>
        </div>)}
      {msg && <p className="mb-2 text-sm">{msg}</p>}
      {!d ? <p className="text-sm text-muted">Loading…</p>
        : items.length === 0 ? <p className="text-sm text-muted">Nothing in the chosen stages right now. Tap the stages above to see more.</p>
        : <div className="space-y-2">{items.slice(0, 40).map((i) => <Item key={i.id} it={i} />)}</div>}
      {items.length > 40 && <p className="mt-2 text-xs text-muted">Showing the 40 most developed of {items.length}.</p>}
    </Card>
  );
}
