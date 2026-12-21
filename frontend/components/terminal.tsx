"use client";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useCallback, useState } from "react";
import {
  api, ApiError, brokerInfo, CalendarResponse, CandlesResponse, decimals, decisionOdds, DecisionRow, oddsText, PaperAccountInfo, PositionRow, RiskUsage,
  SessionsResponse, WatchRow,
} from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { Badge, Card, ErrorNote, Skeleton } from "./ui";

const CandleChart = dynamic(() => import("./CandleChart"), { ssr: false });

export const usd = (x: number | null | undefined) =>
  x === null || x === undefined ? "–" : `${x < 0 ? "-" : ""}$${Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const signTone = (x: number | null | undefined) => (!x ? "text-muted" : x > 0 ? "text-up" : "text-down");
const pairName = (i: string) => i.replace("_", "/");

// ---------- Watchlist ----------
export function Sparkline({ values, className = "h-8 w-24" }: { values: number[]; className?: string }) {
  if (values.length < 2) return <div className={className} />;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * 100).toFixed(2)},${(28 - ((v - min) / span) * 26).toFixed(2)}`).join(" ");
  const up = values[values.length - 1] >= values[0];
  return (
    <svg viewBox="0 0 100 30" preserveAspectRatio="none" className={className} aria-hidden>
      <polyline points={pts} fill="none" stroke={up ? "#22c55e" : "#ef4444"} strokeWidth={1.6} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
    </svg>
  );
}

function rowStatus(r: WatchRow) {
  if (r.market_open === false) return { dot: "bg-muted/50", text: "Closed" };
  if (r.stale || r.mid === null) return { dot: "bg-warn", text: "Stale" };
  return { dot: "bg-up", text: "Live" };
}

export function Watchlist({ rows, error, selected, onSelect }: {
  rows: WatchRow[] | null; error: ApiError | null; selected: string; onSelect: (i: string) => void;
}) {
  return (
    <Card title="Watchlist" right={<Link href="/markets" className="text-xs text-accent-2 hover:underline">All markets</Link>} className="xl:p-3">
      {error && <ErrorNote error={error} />}
      {!rows && !error && <Skeleton className="h-72" />}
      {rows && (
        <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-1">
          {rows.map((r) => {
            const st = rowStatus(r);
            const dp = decimals(r.instrument);
            const active = r.instrument === selected;
            return (
              <li key={r.instrument}>
                <button onClick={() => onSelect(r.instrument)} aria-pressed={active}
                  className={`flex w-full items-center gap-3 rounded-xl border px-3 py-2 text-left transition ${active ? "border-accent/60 bg-accent/10" : "border-line bg-panel-2 hover:border-accent/30"}`}>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className={`h-1.5 w-1.5 rounded-full ${st.dot}`} title={st.text} />
                      <span className="text-sm font-medium">{pairName(r.instrument)}</span>
                    </div>
                    <p className="num text-base">{r.mid !== null ? r.mid.toFixed(dp) : "–"}</p>
                    <p className="text-[11px] text-muted">
                      <span className={`num ${signTone(r.change_pct)}`}>{r.change_pct === null ? "–" : `${r.change_pct > 0 ? "+" : ""}${r.change_pct.toFixed(2)}%`}</span>
                      <span> · spread </span><span className="num">{r.spread_pips !== null ? r.spread_pips.toFixed(1) : "–"}</span>
                    </p>
                  </div>
                  <Sparkline values={r.spark} />
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {rows && <p className="mt-2 text-[11px] text-muted">Change since today&apos;s open (17:00 New York). Lines show the last 48 hours.</p>}
    </Card>
  );
}

// ---------- Chart ----------
const TFS = ["M5", "M15", "H1", "H4", "D"] as const;
const REFRESH: Record<string, number> = { M5: 15000, M15: 30000, H1: 60000, H4: 120000, D: 300000 };

export function ChartPanel({ pair, row }: { pair: string; row?: WatchRow }) {
  const [tf, setTf] = useState<(typeof TFS)[number]>("H1");
  const load = useCallback(() => api<CandlesResponse>(`/api/market/candles/${pair}?tf=${tf}&count=300`), [pair, tf]);
  const { data, error } = usePolling(load, REFRESH[tf], `${pair}-${tf}`, "candles");
  const shown = data && data.instrument === pair && data.granularity === tf ? data : null;
  const dp = decimals(pair);

  return (
    <Card className="xl:p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-lg font-semibold">{pairName(pair)}</h2>
            {shown && (shown.live ? <Badge tone="up">Live</Badge> : <Badge tone="warn">Stored data</Badge>)}
          </div>
          {row && row.bid !== null && row.ask !== null && (
            <p className="num text-xs text-muted">
              Bid {row.bid.toFixed(dp)} · Ask {row.ask.toFixed(dp)}
              {row.day_high !== null && row.day_low !== null && <> · Day {row.day_low.toFixed(dp)} – {row.day_high.toFixed(dp)}</>}
            </p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <div className="flex rounded-xl border border-line bg-panel-2 p-1">
            {TFS.map((t) => (
              <button key={t} onClick={() => setTf(t)} aria-pressed={tf === t}
                className={`rounded-lg px-2.5 py-1 text-xs font-medium ${tf === t ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>{t}</button>
            ))}
          </div>
          <Link href={`/markets/${pair}`} className="text-xs text-accent-2 hover:underline">Full analysis</Link>
        </div>
      </div>
      {error && <ErrorNote error={error} />}
      {shown?.warning && <p className="mb-2 rounded-lg border border-warn/30 bg-warn/10 p-2 text-xs text-warn">{shown.warning}</p>}
      {shown && shown.candles.length > 0 && <CandleChart bars={shown.candles} instrument={pair} heightClass="h-[300px] sm:h-[400px] xl:h-[470px]" />}
      {shown && shown.candles.length === 0 && <p className="text-sm text-muted">No candles available.</p>}
      {!shown && !error && <Skeleton className="h-[300px] sm:h-[400px] xl:h-[470px]" />}
      <p className="mt-2 text-[11px] text-muted"><span className="text-accent-2">EMA 20</span> and <span className="text-sky-400">EMA 50</span> shown.</p>
    </Card>
  );
}

// ---------- Account + risk ----------
function Row({ label, value, cls = "" }: { label: string; value: string; cls?: string }) {
  return <div className="flex items-baseline justify-between gap-3 py-1"><span className="text-xs text-muted">{label}</span><span className={`num text-sm ${cls}`}>{value}</span></div>;
}

export function AccountPanel({ account, broker, label, error }: {
  account: PaperAccountInfo | null; broker: string | null; label: string | null; error: ApiError | null;
}) {
  return (
    <Card title="Account" right={broker && <Badge tone={brokerInfo(broker)?.live ? "warn" : brokerInfo(broker) ? "accent" : "muted"}>{brokerInfo(broker)?.live ? "Real money" : brokerInfo(broker) ? `${brokerInfo(broker)!.title} demo` : "Paper"}</Badge>} className="xl:p-4">
      {error && <ErrorNote error={error} />}
      {!account && !error && <Skeleton className="h-36" />}
      {account && (
        <div>
          <p className="text-xs text-muted">Equity</p>
          <p className="num text-2xl font-semibold">{usd(account.equity)}</p>
          <div className="mt-2 divide-y divide-line/60">
            <Row label="Balance" value={usd(account.balance)} />
            <Row label="Open profit/loss" value={usd(account.unrealised)} cls={signTone(account.unrealised)} />
            <Row label="Today" value={usd(account.today_pnl)} cls={signTone(account.today_pnl)} />
            <Row label="This week" value={usd(account.week_pnl)} cls={signTone(account.week_pnl)} />
            <Row label="Margin used" value={usd(account.margin_used)} />
            {account.margin_available !== null && account.margin_available !== undefined && <Row label="Margin available" value={usd(account.margin_available)} />}
          </div>
          {label && <p className="mt-2 text-[11px] text-muted">{label}</p>}
        </div>
      )}
    </Card>
  );
}

export function RiskMeterPanel({ usage, error }: { usage: RiskUsage | null; error: ApiError | null }) {
  return (
    <Card title="Risk meter" right={<Link href="/settings" className="text-xs text-accent-2 hover:underline">Limits</Link>} className="xl:p-4">
      {error && <ErrorNote error={error} />}
      {!usage && !error && <Skeleton className="h-32" />}
      {usage && (
        <div className="space-y-3">
          {usage.account.streak_pause && <p className="rounded-lg border border-warn/40 bg-warn/10 p-2 text-xs text-warn">{usage.account.streak_pause}</p>}
          {Object.values(usage.account.strategy_pauses ?? {}).map((m) => <p key={m} className="rounded-lg border border-warn/40 bg-warn/10 p-2 text-xs text-warn">{m}</p>)}
          {usage.meters.map((m) => {
            const color = m.pct >= 80 ? "bg-down" : m.pct >= 50 ? "bg-warn" : "bg-up";
            return (
              <div key={m.name}>
                <div className="flex justify-between text-xs"><span>{m.name}</span>
                  <span className="num text-muted">{m.unit === "%" ? `${m.used.toFixed(2)}% of ${m.limit}%` : `${m.used} of ${m.limit}`}</span></div>
                <div className="mt-1 h-2 overflow-hidden rounded-full bg-white/5" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={m.pct} aria-label={m.name}>
                  <div className={`h-full rounded-full ${color}`} style={{ width: `${Math.max(m.pct, m.used > 0 ? 2 : 0)}%` }} />
                </div>
              </div>
            );
          })}
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="text-muted">Per currency:</span>
            {usage.currency_exposure.length === 0 ? <span className="text-muted">no open positions</span>
              : usage.currency_exposure.map((c) => <Badge key={c.currency} tone={c.positions >= c.limit ? "warn" : "muted"}>{c.currency} {c.positions}/{c.limit}</Badge>)}
          </div>
          <p className="text-[11px] text-muted">Each new trade risks {usage.risk_per_trade_pct}% of equity. The risk engine blocks trades past these limits.</p>
        </div>
      )}
    </Card>
  );
}

export function SessionsPanel({ data, error }: { data: SessionsResponse | null; error: ApiError | null }) {
  return (
    <Card title="Sessions" right={data && <Badge tone={data.market_open ? "up" : "muted"}>{data.market_open ? "Market open" : "Market closed"}</Badge>} className="xl:p-4">
      {error && <ErrorNote error={error} />}
      {!data && !error && <Skeleton className="h-24" />}
      {data && (
        <ul className="grid grid-cols-2 gap-2">
          {data.sessions.map((s) => (
            <li key={s.name} className={`rounded-lg border px-2.5 py-1.5 ${s.active ? "border-accent/40 bg-accent/10" : "border-line bg-panel-2"}`}>
              <p className="text-xs font-medium">{s.name}</p>
              <p className="num text-sm">{s.local_time}</p>
              <p className="text-[10px] text-muted">{s.hours}</p>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

// ---------- Bottom tabs ----------
const OUTCOME: Record<string, { text: string; tone: "up" | "down" | "warn" }> = {
  approved: { text: "approved", tone: "up" }, rejected: { text: "risk rejected", tone: "down" },
  ai_rejected: { text: "AI rejected", tone: "down" }, ai_wait: { text: "AI wait", tone: "warn" },
  broker_rejected: { text: "broker rejected", tone: "down" }, unverified: { text: "not confirmed", tone: "warn" },
  no_edge: { text: "no trade: edge not proven", tone: "down" }, proposed: { text: "waiting for you", tone: "warn" },
};

export function TerminalTabs({ positions, posError }: { positions: PositionRow[] | null; posError: ApiError | null }) {
  const [tab, setTab] = useState<"positions" | "journal" | "events">("positions");
  const journal = usePolling(() => (tab === "journal" ? api<{ items: DecisionRow[] }>("/api/trading/decisions?limit=25") : Promise.resolve(null)), 15000, tab);
  const cal = usePolling(() => (tab === "events" ? api<CalendarResponse>("/api/calendar?days=3") : Promise.resolve(null)), 300000, tab);
  const tabs = [
    { key: "positions" as const, label: `Open positions${positions ? ` (${positions.length})` : ""}` },
    { key: "journal" as const, label: "Decision journal" },
    { key: "events" as const, label: "Upcoming events" },
  ];

  return (
    <Card className="xl:p-4">
      <div className="-mx-1 mb-3 flex gap-1 overflow-x-auto" role="tablist">
        {tabs.map((t) => (
          <button key={t.key} role="tab" aria-selected={tab === t.key} onClick={() => setTab(t.key)}
            className={`whitespace-nowrap rounded-lg px-3 py-1.5 text-sm ${tab === t.key ? "bg-accent/15 text-accent-2" : "text-muted hover:text-ink"}`}>{t.label}</button>
        ))}
        <Link href="/trading" className="ml-auto self-center whitespace-nowrap px-2 text-xs text-accent-2 hover:underline">Trading page</Link>
      </div>

      {tab === "positions" && (
        <>
          {posError && <ErrorNote error={posError} />}
          {!positions && !posError && <Skeleton className="h-24" />}
          {positions && positions.length === 0 && <p className="text-sm text-muted">No open positions. Close or manage positions on the Trading page.</p>}
          {positions && positions.length > 0 && (
            <div className="-mx-4 overflow-x-auto sm:mx-0">
              <table className="w-full min-w-[640px] text-sm">
                <thead><tr className="border-b border-line text-left text-xs text-muted">
                  <th className="px-4 py-1.5 font-medium sm:pl-0">Position</th><th className="px-2 text-right font-medium">Units</th>
                  <th className="px-2 text-right font-medium">Entry</th><th className="px-2 text-right font-medium">Stop</th>
                  <th className="px-2 text-right font-medium">Target</th><th className="px-2 text-right font-medium">Open P/L</th>
                  <th className="px-4 font-medium sm:pr-0">Strategy</th></tr></thead>
                <tbody>
                  {positions.map((p) => {
                    const dp = decimals(p.instrument);
                    return (
                      <tr key={p.id} className="border-b border-line/60 last:border-0">
                        <td className="px-4 py-2 sm:pl-0"><span className={p.direction === 1 ? "text-up" : "text-down"}>{p.direction === 1 ? "Buy" : "Sell"}</span> {pairName(p.instrument)} {p.simulated ? <Badge>SIM</Badge> : <Badge tone="accent">OANDA</Badge>}</td>
                        <td className="num px-2 text-right">{p.units.toLocaleString()}</td>
                        <td className="num px-2 text-right">{p.entry_price.toFixed(dp)}</td>
                        <td className="num px-2 text-right">{p.stop.toFixed(dp)}</td>
                        <td className="num px-2 text-right">{p.target !== null ? p.target.toFixed(dp) : "–"}</td>
                        <td className={`num px-2 text-right ${signTone(p.unrealised_usd)}`}>{usd(p.unrealised_usd)}</td>
                        <td className="px-4 text-xs text-muted sm:pr-0">{p.strategy}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {tab === "journal" && (
        <>
          {journal.error && <ErrorNote error={journal.error} />}
          {!journal.data && !journal.error && <Skeleton className="h-24" />}
          {journal.data && journal.data.items.length === 0 && <p className="text-sm text-muted">No decisions yet. They appear when a running strategy sees a new signal.</p>}
          {journal.data && journal.data.items.length > 0 && (
            <ul className="divide-y divide-line/60 text-sm">
              {journal.data.items.map((d) => {
                const o = OUTCOME[d.outcome] ?? { text: d.outcome, tone: "warn" as const };
                return (
                  <li key={d.id} className="flex flex-wrap items-center gap-2 py-2">
                    <span className="num text-xs text-muted">{new Date(d.time).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}</span>
                    <span className={d.direction === 1 ? "text-up" : "text-down"}>{d.direction === 1 ? "Buy" : "Sell"}</span>
                    <span>{pairName(d.instrument)}</span>
                    <Badge tone={o.tone}>{o.text}</Badge>
                    <span className="w-full text-xs text-muted sm:w-auto sm:flex-1">{d.strategy} · {d.reason}</span>
                    {oddsText(decisionOdds(d)) && <span className="w-full text-xs text-accent-2">{oddsText(decisionOdds(d))}</span>}
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}

      {tab === "events" && (
        <>
          {cal.error && <ErrorNote error={cal.error} />}
          {!cal.data && !cal.error && <Skeleton className="h-24" />}
          {cal.data && !cal.data.configured && <p className="text-sm text-warn">Economic calendar not connected, so news risk is unknown.</p>}
          {cal.data?.configured && (() => {
            const ev = cal.data.events.filter((e) => e.minutes_away > -30);
            return ev.length === 0 ? <p className="text-sm text-muted">No high-impact events in the next 3 days.</p> : (
              <ul className="divide-y divide-line/60 text-sm">
                {ev.slice(0, 12).map((e) => (
                  <li key={e.time + e.title} className="flex items-center gap-3 py-2">
                    <Badge tone="accent">{e.currency}</Badge><span className="flex-1">{e.title}</span>
                    <span className="num text-xs text-muted">{new Date(e.time).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" })}</span>
                  </li>
                ))}
              </ul>
            );
          })()}
        </>
      )}
    </Card>
  );
}
