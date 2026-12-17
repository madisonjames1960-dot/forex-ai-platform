"use client";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams } from "next/navigation";
import { fmtR, num, VERDICT, VerdictBadge } from "@/components/lab";
import { Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, decimals, Group, Metrics, RunDetail } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const EquityChart = dynamic(() => import("@/components/lab").then((m) => m.EquityChart), { ssr: false });

const ROWS: [string, (m: Metrics) => string][] = [
  ["Trades", (m) => String(m.trades)],
  ["Win rate", (m) => num(m.win_rate, 1, "%")],
  ["Expectancy", (m) => fmtR(m.expectancy_r)],
  ["Profit factor", (m) => num(m.profit_factor)],
  ["Return", (m) => num(m.net_return_pct, 1, "%")],
  ["Max drawdown", (m) => num(m.max_drawdown_pct, 1, "%")],
  ["Sharpe", (m) => num(m.sharpe)],
  ["Avg win / loss", (m) => `${fmtR(m.avg_win_r)} / ${fmtR(m.avg_loss_r)}`],
  ["Worst losing streak", (m) => String(m.max_consecutive_losses ?? "–")],
  ["Costs paid", (m) => (m.total_costs_usd === undefined ? "–" : `$${m.total_costs_usd.toLocaleString()}`)],
];

function GroupTable({ title, g }: { title: string; g?: Group }) {
  if (!g || Object.keys(g).length === 0) return null;
  return (
    <div>
      <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{title}</p>
      <table className="w-full text-sm">
        <tbody>
          {Object.entries(g).map(([k, v]) => (
            <tr key={k} className="border-b border-line/60 last:border-0">
              <td className="py-1.5 pr-2">{k}</td><td className="num px-2 text-right text-muted">{v.trades}</td>
              <td className="num px-2 text-right">{num(v.win_rate, 0, "%")}</td>
              <td className={`num pl-2 text-right ${(v.expectancy_r ?? 0) > 0 ? "text-up" : "text-down"}`}>{fmtR(v.expectancy_r)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function RunPage() {
  const { id } = useParams<{ id: string }>();
  const { data: r, error } = usePolling(() => api<RunDetail>(`/api/lab/runs/${id}`), 3600000, id);
  if (error) return <ErrorNote error={error} />;
  if (!r) return <Skeleton className="h-96" />;
  const s = r.summary;
  const v = VERDICT[r.verdict];
  const dp = decimals(r.instrument);

  return (
    <div className="space-y-5">
      <div>
        <Link href="/lab" className="text-xs text-muted hover:text-ink">&larr; Strategy Lab</Link>
        <h1 className="text-2xl font-semibold">{r.strategy_name} · {r.instrument.replace("_", "/")}</h1>
        <p className="text-sm text-muted">v{r.version} · {r.timeframe} · {new Date(r.period_start).toLocaleDateString()} to {new Date(r.period_end).toLocaleDateString()} · {s.bars.toLocaleString()} candles</p>
      </div>

      <div className={`rounded-2xl border p-4 ${v.tone === "up" ? "border-up/30 bg-up/10" : v.tone === "warn" ? "border-warn/30 bg-warn/10" : v.tone === "down" ? "border-down/30 bg-down/10" : "border-line bg-panel"}`}>
        <div className="flex items-center gap-2"><VerdictBadge v={r.verdict} /><p className="text-sm font-medium">{v.text}</p></div>
        <ul className="mt-3 space-y-1 text-sm">
          {s.reasons.map((x) => <li key={x} className={x.startsWith("PASS") ? "text-up" : x.startsWith("FAIL") ? "text-down" : "text-ink/90"}>{x.replace(/^(PASS|FAIL): /, x.startsWith("PASS") ? "✓ " : "✕ ")}</li>)}
        </ul>
        <p className="mt-3 text-xs text-muted">{r.label}.</p>
      </div>

      <Card title="Equity over the whole period (chosen settings)">
        <EquityChart points={s.equity_full} split={1} />
        <p className="mt-2 text-xs text-muted">Starts at $10,000 with {r.costs.risk_pct}% risk per trade. Settings were chosen using data before {new Date(s.split_time).toLocaleDateString()} only; everything after that date was unseen.</p>
      </Card>

      <Card title="Results by test">
        <div className="-mx-4 overflow-x-auto sm:mx-0">
          <table className="w-full min-w-[520px] text-sm">
            <thead><tr className="border-b border-line text-left text-xs text-muted">
              <th className="px-4 py-2 font-medium sm:pl-0"></th><th className="px-2 text-right font-medium">Tuning data (70%)</th>
              <th className="px-2 text-right font-medium text-ink">Unseen data (30%)</th><th className="px-4 text-right font-medium sm:pr-0">Higher costs</th></tr></thead>
            <tbody>
              {ROWS.map(([label, f]) => (
                <tr key={label} className="border-b border-line/60 last:border-0">
                  <td className="px-4 py-1.5 text-muted sm:pl-0">{label}</td>
                  <td className="num px-2 text-right text-muted">{f(s.in_sample)}</td>
                  <td className="num px-2 text-right">{f(s.out_of_sample)}</td>
                  <td className="num px-4 text-right text-muted sm:pr-0">{label === "Expectancy" ? fmtR(s.cost_stress.expectancy_r) : label === "Profit factor" ? num(s.cost_stress.profit_factor) : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-muted">Higher costs = {s.cost_stress.spread_multiplier}× spread and {s.cost_stress.slippage_pips} pips slippage. {s.skipped_signals_oos} unseen-period signals were void because price had already passed the stop or target at the next open.</p>
      </Card>

      <div className="grid gap-5 lg:grid-cols-2">
        <Card title="Walk-forward (re-tuned before each window)">
          <p className="mb-2 text-sm">Combined: <span className="num">{s.walk_forward.trades}</span> trades, <span className={`num ${(s.walk_forward.expectancy_r ?? 0) > 0 ? "text-up" : "text-down"}`}>{fmtR(s.walk_forward.expectancy_r)}</span> per trade{s.walk_forward.efficiency !== null && <>, efficiency <span className="num">{num(s.walk_forward.efficiency)}</span></>}.</p>
          <table className="w-full text-sm">
            <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1.5 font-medium">Window</th><th className="text-right font-medium">Tuning</th><th className="text-right font-medium">Trades</th><th className="text-right font-medium">Blind result</th></tr></thead>
            <tbody>
              {s.walk_forward.windows.map((w) => (
                <tr key={w.start} className="border-b border-line/60 last:border-0">
                  <td className="py-1.5 text-xs">{new Date(w.start).toLocaleDateString()} – {new Date(w.end).toLocaleDateString()}</td>
                  <td className="num text-right text-muted">{fmtR(w.train_expectancy_r)}</td>
                  <td className="num text-right">{w.test_trades}</td>
                  <td className={`num text-right ${(w.test_expectancy_r ?? 0) > 0 ? "text-up" : "text-down"}`}>{fmtR(w.test_expectancy_r)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-2 text-xs text-muted">Efficiency = blind result ÷ tuning result. Near 1 is good; near 0 or negative means the tuning was mostly luck.</p>
        </Card>

        <Card title="Robustness">
          <div className="space-y-2 text-sm">
            <p>{s.stability.settings_tested} settings tested. Profitable on tuning data: <span className="num">{Math.round(s.stability.is_profitable_share * 100)}%</span>. Profitable on unseen data: <span className="num">{s.stability.oos_profitable_share === null ? "–" : `${Math.round(s.stability.oos_profitable_share * 100)}%`}</span>.</p>
            <p className="text-xs text-muted">If only one lucky setting works, the strategy is fragile. A robust one works across most nearby settings.</p>
            <p className="pt-2 text-xs text-muted">Chosen settings: <span className="num text-ink/80">{Object.entries(s.chosen_params).map(([k, x]) => `${k}=${x}`).join(", ")}</span></p>
          </div>
        </Card>
      </div>

      <Card title="Unseen period breakdown">
        <div className="grid gap-5 md:grid-cols-3">
          <GroupTable title="By session (entry time)" g={s.out_of_sample.by_session} />
          <GroupTable title="By year" g={s.out_of_sample.by_year} />
          <GroupTable title="By direction" g={s.out_of_sample.by_direction} />
        </div>
      </Card>

      <Card title={`Unseen-period trades (last ${Math.min(50, s.oos_trades.length)})`}>
        <div className="-mx-4 overflow-x-auto sm:mx-0">
          <table className="w-full min-w-[640px] text-sm">
            <thead><tr className="border-b border-line text-left text-xs text-muted">
              <th className="px-4 py-1.5 font-medium sm:pl-0">Opened</th><th className="px-2 font-medium">Side</th><th className="px-2 text-right font-medium">Entry</th>
              <th className="px-2 text-right font-medium">Exit</th><th className="px-2 font-medium">Exit reason</th><th className="px-2 text-right font-medium">Result</th><th className="px-4 text-right font-medium sm:pr-0">P/L</th></tr></thead>
            <tbody>
              {s.oos_trades.slice(-50).reverse().map((t) => (
                <tr key={t.entry_time} className="border-b border-line/60 last:border-0">
                  <td className="px-4 py-1.5 text-xs sm:pl-0">{new Date(t.entry_time).toLocaleString()}</td>
                  <td className={`px-2 ${t.direction === 1 ? "text-up" : "text-down"}`}>{t.direction === 1 ? "Buy" : "Sell"}</td>
                  <td className="num px-2 text-right">{t.entry.toFixed(dp)}</td>
                  <td className="num px-2 text-right">{t.exit.toFixed(dp)}</td>
                  <td className="px-2 text-xs text-muted">{t.exit_reason}</td>
                  <td className={`num px-2 text-right ${t.r > 0 ? "text-up" : "text-down"}`}>{fmtR(t.r)}</td>
                  <td className="num px-4 text-right sm:pr-0">${t.pnl_usd.toFixed(0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {s.oos_trades.length === 0 && <p className="text-sm text-muted">No trades in the unseen period.</p>}
      </Card>
    </div>
  );
}
