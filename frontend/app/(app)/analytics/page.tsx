"use client";
import dynamic from "next/dynamic";
import { useState } from "react";
import { HealthCard } from "@/components/intel";
import ResearchCard from "@/components/ResearchCard";
import { Badge, Card, ErrorNote, Skeleton } from "@/components/ui";
import { Analytics, AnalyticsResponse, api, BacktestRow, CompareCell, CompareRow, GroupUsd, ResultSource, TradeLine } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const EquityChart = dynamic(() => import("@/components/lab").then((m) => m.EquityChart), { ssr: false });
const n = (x: number | null | undefined, d = 2, s = "") => (x === null || x === undefined ? "–" : `${x.toFixed(d)}${s}`);
const rr = (x: number | null | undefined) => (x === null || x === undefined ? "–" : `${x > 0 ? "+" : ""}${x.toFixed(2)}R`);

function Table({ title, g, note }: { title: string; g: GroupUsd; note?: string }) {
  const rows = Object.entries(g);
  return (
    <Card title={title}>
      {rows.length === 0 ? <p className="text-sm text-muted">No closed trades yet.</p> : (
        <div className="-mx-4 overflow-x-auto sm:mx-0">
          <table className="w-full min-w-[360px] text-sm">
            <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1.5 pl-4 font-medium sm:pl-0"></th><th className="px-2 text-right font-medium">Trades</th>
              <th className="px-2 text-right font-medium">Win %</th><th className="px-2 text-right font-medium">Avg R</th><th className="pr-4 text-right font-medium sm:pr-0">Net</th></tr></thead>
            <tbody>
              {rows.map(([k, v]) => (
                <tr key={k} className="border-b border-line/60 last:border-0">
                  <td className="py-1.5 pl-4 pr-2 sm:pl-0">{k}</td><td className="num px-2 text-right text-muted">{v.trades}</td>
                  <td className="num px-2 text-right">{v.win_rate}%</td>
                  <td className={`num px-2 text-right ${v.expectancy_r > 0 ? "text-up" : "text-down"}`}>{v.expectancy_r.toFixed(2)}</td>
                  <td className={`num pr-4 text-right sm:pr-0 ${v.net_usd > 0 ? "text-up" : v.net_usd < 0 ? "text-down" : ""}`}>${v.net_usd.toFixed(2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {note && <p className="mt-2 text-xs text-muted">{note}</p>}
    </Card>
  );
}

function Trades({ title, items }: { title: string; items: TradeLine[] }) {
  return (
    <Card title={title}>
      {items.length === 0 ? <p className="text-sm text-muted">No closed trades yet.</p> : (
        <ul className="space-y-1 text-sm">
          {items.map((t) => (
            <li key={t.id} className="flex flex-wrap items-center gap-2">
              <span className={t.side === "Buy" ? "text-up" : "text-down"}>{t.side}</span><span>{t.pair}</span>
              <span className="text-xs text-muted">{t.strategy} · {t.exit_reason ?? ""} · {t.closed_at ? new Date(t.closed_at).toLocaleDateString() : ""}</span>
              <span className={`num ml-auto ${t.r > 0 ? "text-up" : "text-down"}`}>{rr(t.r)} · ${t.pnl_usd.toFixed(2)}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

const HEALTH: Record<CompareRow["health"], { tone: "up" | "warn" | "down" | "muted"; text: string }> = {
  as_tested: { tone: "up", text: "as tested" }, weaker: { tone: "warn", text: "weaker than tested" },
  losing: { tone: "down", text: "losing" }, too_early: { tone: "muted", text: "too early" },
};
const cell = (c: CompareCell) => (c ? `${c.trades} · ${rr(c.expectancy_r)}` : "–");

function Compare({ rows }: { rows: CompareRow[] }) {
  return (
    <Card title="Tested vs practice vs real (per strategy and pair)">
      {rows.length === 0 ? <p className="text-sm text-muted">No strategy has passed the Lab or traded yet.</p> : (
        <div className="-mx-4 overflow-x-auto sm:mx-0">
          <table className="w-full min-w-[640px] text-sm">
            <thead><tr className="border-b border-line text-left text-xs text-muted">
              <th className="py-1.5 pl-4 font-medium sm:pl-0">Strategy / pair</th><th className="px-2 font-medium">Backtest (unseen)</th>
              <th className="px-2 font-medium">Paper</th><th className="px-2 font-medium">Demo</th><th className="px-2 font-medium">Real</th>
              <th className="px-2 font-medium">Signals</th><th className="pr-4 font-medium sm:pr-0">So far</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.strategy + r.pair} className="border-b border-line/60 last:border-0">
                  <td className="py-1.5 pl-4 pr-2 sm:pl-0">{r.strategy}<span className="text-muted"> · {r.pair}</span></td>
                  <td className="num px-2">{cell(r.backtest)}</td><td className="num px-2">{cell(r.paper)}</td><td className="num px-2">{cell(r.demo)}</td>
                  <td className="num px-2">{cell(r.real)}</td><td className="num px-2">{cell(r.signals)}</td>
                  <td className="pr-4 sm:pr-0"><Badge tone={HEALTH[r.health].tone}>{HEALTH[r.health].text}</Badge></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-2 text-xs text-muted">Each cell: trades · average result per trade. &quot;So far&quot; compares demo (or paper) with the Lab once there are 10+ practice trades.</p>
    </Card>
  );
}

function Backtest({ rows }: { rows: BacktestRow[] }) {
  return (
    <Card title="Strategy Lab results (unseen prices only)">
      {rows.length === 0 ? <p className="text-sm text-muted">No Lab tests yet. Run one on the Lab page.</p> : (
        <div className="-mx-4 overflow-x-auto sm:mx-0">
          <table className="w-full min-w-[600px] text-sm">
            <thead><tr className="border-b border-line text-left text-xs text-muted">
              <th className="py-1.5 pl-4 font-medium sm:pl-0">Strategy / pair</th><th className="px-2 font-medium">Verdict</th><th className="px-2 text-right font-medium">Trades</th>
              <th className="px-2 text-right font-medium">Win %</th><th className="px-2 text-right font-medium">Avg R</th><th className="px-2 text-right font-medium">Profit factor</th>
              <th className="pr-4 text-right font-medium sm:pr-0">Max drop</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.run_id} className="border-b border-line/60 last:border-0">
                  <td className="py-1.5 pl-4 pr-2 sm:pl-0">{r.strategy}<span className="text-muted"> · {r.pair}</span></td>
                  <td className="px-2"><Badge tone={r.verdict === "promising" ? "up" : r.verdict === "weak" ? "warn" : "muted"}>{r.verdict.replace("_", " ")}</Badge></td>
                  <td className="num px-2 text-right">{r.trades}</td><td className="num px-2 text-right">{n(r.win_rate, 1, "%")}</td>
                  <td className={`num px-2 text-right ${(r.expectancy_r ?? 0) > 0 ? "text-up" : "text-down"}`}>{rr(r.expectancy_r)}</td>
                  <td className="num px-2 text-right">{n(r.profit_factor)}</td><td className="num pr-4 text-right sm:pr-0">{n(r.max_drawdown_pct, 1, "%")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function Results({ a, source }: { a: Analytics; source: ResultSource }) {
  const m = a.metrics;
  const cards: [string, string][] = [
    ["Trades", String(m.trades)], ["Win rate", n(m.win_rate, 1, "%")], ["Profit factor", n(m.profit_factor)],
    ["Avg result", rr(m.expectancy_r)], ["Net", m.net_usd === undefined ? "–" : `$${m.net_usd.toFixed(2)}`],
    ["Max drawdown", n(m.max_drawdown_pct, 2, "%")], ["Worst losing streak", String(m.max_consecutive_losses ?? "–")],
    ["Costs paid", m.total_costs_usd === undefined ? "–" : `$${m.total_costs_usd.toFixed(2)}`],
  ];
  return (
    <>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {cards.map(([k, v]) => <div key={k} className="rounded-xl border border-line bg-panel p-3"><p className="text-xs text-muted">{k}</p><p className="num mt-1 text-lg font-semibold">{v}</p></div>)}
      </div>
      {m.trades > 0 && m.trades < 30 && <p className="rounded-xl border border-warn/30 bg-warn/10 p-3 text-sm text-warn">Only {m.trades} closed trades. Fewer than 30 trades says very little.</p>}
      <Card title={`Equity (${source === "real" ? "real money" : source === "demo" ? "demo account" : source === "signals" ? "signals, followed at live prices" : "simulated"})`}>
        {a.equity.length < 2 ? <p className="text-sm text-muted">The equity curve appears after this account has been active for a while.</p> : <EquityChart points={a.equity} />}
      </Card>
      <div className="grid gap-5 lg:grid-cols-2">
        <Trades title="Best trades" items={a.best} />
        <Trades title="Worst trades" items={a.worst} />
        <Table title="By strategy" g={a.by_strategy} />
        <Table title="By pair" g={a.by_pair} />
        <Table title="By month" g={a.by_month} />
        <Table title="By week" g={a.by_week} />
        <Table title="By session (entry time, UTC)" g={a.by_session} />
        <Table title="By timeframe" g={a.by_timeframe} note="Every strategy trades on finished 1-hour candles." />
        <Table title="By exit reason" g={a.by_exit} />
        <Card title="Why trades were rejected">
          {Object.keys(a.rejection_reasons).length === 0 ? <p className="text-sm text-muted">No rejected signals yet.</p> : (
            <ul className="space-y-1 text-sm">{Object.entries(a.rejection_reasons).map(([k, v]) => <li key={k} className="flex justify-between"><span>{k}</span><span className="num text-muted">{v}</span></li>)}</ul>
          )}
          <p className="mt-2 text-xs text-muted">Each risk rule that blocked a signal (last 500 rejections, all accounts).</p>
        </Card>
      </div>
      {m.trades > 0 && <p className="text-xs text-muted">Average best move while open {n(m.avg_mfe_pips, 1)} pips, worst {n(m.avg_mae_pips, 1)} pips{m.avg_entry_slippage_pips !== undefined ? `, average entry slippage ${n(m.avg_entry_slippage_pips, 2)} pips` : ""}.</p>}
    </>
  );
}

export default function AnalyticsPage() {
  const [source, setSource] = useState<ResultSource | null>(null);
  const { data: a, error } = usePolling(() => api<AnalyticsResponse>(`/api/trading/analytics${source ? `?source=${source}` : ""}`), 60000, source ?? "", "analytics");
  if (error) return <ErrorNote error={error} />;
  if (!a) return <Skeleton className="h-96" />;
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Analytics</h1>
        <p className="text-sm text-muted">Results are never mixed: pick where they came from.</p>
      </div>
      <div className="-mx-4 flex gap-2 overflow-x-auto px-4 sm:mx-0 sm:px-0" role="tablist" aria-label="Results from">
        {a.sources.map((t) => (
          <button key={t.key} role="tab" aria-selected={a.source === t.key} onClick={() => setSource(t.key)}
            className={`shrink-0 rounded-full border px-3 py-1.5 text-sm ${a.source === t.key ? (t.key === "real" ? "border-down bg-down text-white" : "border-accent bg-accent/15 text-ink") : "border-line text-muted"}`}>
            {t.title} <span className="num text-xs opacity-80">{t.trades}{t.open ? ` +${t.open} open` : ""}</span>
            {a.current_source === t.key && <span className="ml-1 text-[10px] opacity-80">(now)</span>}
          </button>
        ))}
      </div>
      <p className="text-sm text-muted">{a.label}</p>
      {"backtest" in a ? <Backtest rows={a.backtest} /> : <Results a={a} source={a.source} />}
      <Compare rows={a.compare} />
      <HealthCard />
      <ResearchCard />
    </div>
  );
}
