"use client";
import dynamic from "next/dynamic";
import { HealthCard } from "@/components/intel";
import ResearchCard from "@/components/ResearchCard";
import { Card, ErrorNote, Skeleton } from "@/components/ui";
import { Analytics, api, GroupUsd } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const EquityChart = dynamic(() => import("@/components/lab").then((m) => m.EquityChart), { ssr: false });
const n = (x: number | null | undefined, d = 2, s = "") => (x === null || x === undefined ? "–" : `${x.toFixed(d)}${s}`);

function Table({ title, g }: { title: string; g: GroupUsd }) {
  const rows = Object.entries(g);
  return (
    <Card title={title}>
      {rows.length === 0 ? <p className="text-sm text-muted">No closed trades yet.</p> : (
        <table className="w-full text-sm">
          <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1.5 font-medium"></th><th className="px-2 text-right font-medium">Trades</th>
            <th className="px-2 text-right font-medium">Win %</th><th className="px-2 text-right font-medium">Avg R</th><th className="text-right font-medium">Net</th></tr></thead>
          <tbody>
            {rows.map(([k, v]) => (
              <tr key={k} className="border-b border-line/60 last:border-0">
                <td className="py-1.5 pr-2">{k}</td><td className="num px-2 text-right text-muted">{v.trades}</td>
                <td className="num px-2 text-right">{v.win_rate}%</td>
                <td className={`num px-2 text-right ${v.expectancy_r > 0 ? "text-up" : "text-down"}`}>{v.expectancy_r.toFixed(2)}</td>
                <td className={`num text-right ${v.net_usd > 0 ? "text-up" : v.net_usd < 0 ? "text-down" : ""}`}>${v.net_usd.toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

export default function AnalyticsPage() {
  const { data: a, error } = usePolling(() => api<Analytics>("/api/trading/analytics"), 60000, "", "analytics");
  if (error) return <ErrorNote error={error} />;
  if (!a) return <Skeleton className="h-96" />;
  const m = a.metrics;
  const cards: [string, string][] = [
    ["Trades", String(m.trades)], ["Win rate", n(m.win_rate, 1, "%")], ["Profit factor", n(m.profit_factor)],
    ["Avg result", m.expectancy_r === undefined ? "–" : `${m.expectancy_r > 0 ? "+" : ""}${m.expectancy_r.toFixed(2)}R`],
    ["Net", m.net_usd === undefined ? "–" : `$${m.net_usd.toFixed(2)}`], ["Max drawdown", n(m.max_drawdown_pct, 2, "%")],
    ["Worst losing streak", String(m.max_consecutive_losses ?? "–")], ["Costs paid", m.total_costs_usd === undefined ? "–" : `$${m.total_costs_usd.toFixed(2)}`],
  ];

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Analytics</h1>
        <p className="text-sm text-muted">{a.label} Compare with the Lab report before trusting any strategy: paper results should look similar.</p>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {cards.map(([k, v]) => <div key={k} className="rounded-xl border border-line bg-panel p-3"><p className="text-xs text-muted">{k}</p><p className="num mt-1 text-lg font-semibold">{v}</p></div>)}
      </div>
      {m.trades > 0 && m.trades < 30 && <p className="rounded-xl border border-warn/30 bg-warn/10 p-3 text-sm text-warn">Only {m.trades} closed trades. Fewer than 30 trades says very little; keep paper trading.</p>}
      <Card title="Equity (simulated)">
        {a.equity.length < 2 ? <p className="text-sm text-muted">The equity curve appears after the runner has been active for a while.</p> : <EquityChart points={a.equity} />}
      </Card>
      <div className="grid gap-5 lg:grid-cols-2">
        <Table title="By strategy" g={a.by_strategy} />
        <Table title="By pair" g={a.by_pair} />
        <Table title="By session (entry time, UTC)" g={a.by_session} />
        <Table title="By exit reason" g={a.by_exit} />
      </div>
      <HealthCard />
      <ResearchCard />
      <Card title="Why trades were rejected">
        {Object.keys(a.rejection_reasons).length === 0 ? <p className="text-sm text-muted">No rejected signals yet.</p> : (
          <ul className="space-y-1 text-sm">{Object.entries(a.rejection_reasons).map(([k, v]) => <li key={k} className="flex justify-between"><span>{k}</span><span className="num text-muted">{v}</span></li>)}</ul>
        )}
        <p className="mt-2 text-xs text-muted">Counts of each risk rule that blocked a signal (last 500 rejections).</p>
      </Card>
      {m.trades > 0 && <p className="text-xs text-muted">Average best move while open (MFE) {n(m.avg_mfe_pips, 1)} pips, average worst move (MAE) {n(m.avg_mae_pips, 1)} pips.</p>}
    </div>
  );
}
