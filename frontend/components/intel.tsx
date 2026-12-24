"use client";
// The intelligence and learning layer on screen: daily briefing, market conditions and currency strength,
// strategy health, trade explanations and reviews, risk explainer. Plain summaries first; details on tap.
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { Badge, Card, ErrorNote, Skeleton } from "./ui";

// ---------- types (match backend app/intel) ----------
export type Briefing = {
  day: string; created_at: string; written_by: "ai" | "rules"; written_by_text: string; headline: string;
  confirmed: string[]; possible: string[]; view: string; cautions: string[]; note: string; can_refresh_after: string;
  facts: { prices_live: boolean; calendar_known: boolean; sources: Record<string, string> };
};
export type PairCondition = {
  instrument: string; primary: string; labels: string[]; label_text: string; headline: string; details: string[];
  meanings?: Record<string, string>; evidence?: Record<string, number | string | null>; source: string; as_of?: string | null;
};
type StrengthRow = { currency: string; name: string; score: number; rank: number };
export type ConditionsResp = {
  pairs: PairCondition[];
  strength: { today: StrengthRow[]; five_days: StrengthRow[]; today_text: string; five_days_text: string; live: boolean; error?: string | null; how: string };
  meanings: Record<string, string>; generated_at: string;
};
type HealthRow = {
  strategy: string; strategy_name: string; instrument: string; pair: string; source: string; source_text: string;
  running: boolean; status: string; status_text: string; summary: string; reasons: string[]; recommendation: string | null;
  metrics: { trades: number; wins?: number; losses?: number; win_rate?: number; avg_win_usd?: number | null; avg_loss_usd?: number | null;
    avg_r?: number; profit_factor?: number | null; total_usd?: number; max_drawdown_r?: number; costs_usd?: number;
    max_losing_streak?: number; current_losing_streak?: number };
  lab: { trades: number; win_rate: number | null; expectancy_r: number | null; profit_factor: number | null; source_text: string } | null;
  by_condition: { condition: string; trades: number; win_rate: number; avg_r: number; enough: boolean; note: string | null }[];
  activity?: { signals: number; weeks: number; expected: number | null; flag: string | null; text: string;
    outcomes: Record<string, number>; top_blockers: [string, number][] } | null;
};
type Explain = {
  headline: string; pair: string; action: string; meaning: string; price: number | null; why: string; strategy: string;
  supports: string[]; could_fail: string[]; entry: number | null; stop: number; target: number | null; stop_pips: number | null;
  target_pips: number | null; units: number; risk_usd: number; risk_pct: number | null; risk_text: string;
  news: { title: string; currency: string; minutes_away: number }[]; news_text: string; confidence_text: string;
  evidence: string | null; account_source: string; disclaimer: string; rebuilt_note?: string;
};
type Review = { headline: string; why_entered: string; expected: string; what_happened: string; why_closed: string;
  execution: string | null; lesson: string; source_text: string; costs: string | null };

const STATUS_TONE: Record<string, "up" | "down" | "warn" | "accent" | "muted"> = {
  healthy: "up", watch: "warn", needs_review: "down", too_early: "muted", no_test: "muted",
};
const LABEL_TONE: Record<string, "up" | "down" | "warn" | "accent" | "muted"> = {
  trending_up: "up", trending_down: "down", sideways: "muted", unclear: "muted", high_volatility: "warn",
  low_volatility: "muted", possible_breakout: "accent", possible_reversal: "warn", unusual_move: "warn", no_data: "muted",
};
const SHORT: Record<string, string> = {
  trending_up: "Trending up", trending_down: "Trending down", sideways: "Sideways", unclear: "No clear direction",
  high_volatility: "Very jumpy", low_volatility: "Very quiet", possible_breakout: "Possible breakout",
  possible_reversal: "Possible turn", unusual_move: "Unusual move", no_data: "No data",
};

export const askHref = (q: string) => `/assistant?q=${encodeURIComponent(q)}`;

export function AskLink({ q, children = "Ask the tutor about this" }: { q: string; children?: React.ReactNode }) {
  return <Link href={askHref(q)} className="text-xs text-accent-2 hover:underline">{children} →</Link>;
}

function More({ label = "More detail", children }: { label?: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button onClick={() => setOpen(!open)} aria-expanded={open} className="text-xs text-muted underline hover:text-ink">
        {open ? "Hide detail" : label}
      </button>
      {open && <div className="mt-2">{children}</div>}
    </div>
  );
}

function Bullets({ items, tone = "" }: { items: string[]; tone?: string }) {
  if (!items.length) return null;
  return <ul className={`list-disc space-y-1 pl-5 text-sm ${tone}`}>{items.map((t) => <li key={t}>{t}</li>)}</ul>;
}

// ---------- daily briefing ----------
export function BriefingCard({ compact = false }: { compact?: boolean }) {
  const b = usePolling(() => api<Briefing>("/api/intel/briefing"), 15 * 60000, "", "briefing");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const d = b.data;
  const refresh = async () => {
    setBusy(true);
    setErr(null);
    try {
      const nb = await api<Briefing>("/api/intel/briefing?refresh=true");
      if (d && nb.created_at === d.created_at) setErr("It was written less than an hour ago, so it's still current. You can refresh once an hour.");
      b.refresh();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Refresh failed");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card title="Today's market briefing" right={d && <span className="text-xs text-muted">{new Date(d.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>}>
      {b.error && !d && <ErrorNote error={b.error} />}
      {!d && !b.error && <Skeleton className="h-20" />}
      {d && (
        <div className="space-y-3">
          <p className="text-base font-medium leading-snug">{d.headline}</p>
          {d.cautions.length > 0 && <div className="rounded-xl border border-warn/30 bg-warn/10 p-3"><Bullets items={d.cautions} tone="text-warn" /></div>}
          {!compact && <Bullets items={d.confirmed} />}
          <p className="text-sm text-ink/90">{d.view}</p>
          <More label={compact ? "Read the full briefing" : "Where this comes from"}>
            <div className="space-y-3">
              {compact && <Bullets items={d.confirmed} />}
              {d.possible.length > 0 && <div><p className="text-xs font-medium text-muted">Possible explanations (not confirmed)</p><Bullets items={d.possible} /></div>}
              <p className="text-xs text-muted">{d.written_by_text} {d.note}</p>
              <ul className="text-xs text-muted">{Object.entries(d.facts.sources).map(([k, v]) => <li key={k}><span className="capitalize">{k}</span>: {v}</li>)}</ul>
              {!d.facts.prices_live && <p className="text-xs text-warn">Live prices weren&apos;t available when this was written.</p>}
            </div>
          </More>
          <div className="flex flex-wrap items-center gap-3">
            <AskLink q="Explain today's market briefing to me in simple words." />
            <button onClick={refresh} disabled={busy} className="text-xs text-muted underline disabled:opacity-50">{busy ? "Refreshing…" : "Refresh"}</button>
          </div>
          {err && <p className="text-xs text-muted">{err}</p>}
        </div>
      )}
    </Card>
  );
}

// ---------- market conditions + currency strength ----------
function StrengthBars({ rows }: { rows: StrengthRow[] }) {
  if (!rows.length) return <p className="text-sm text-muted">Not enough live prices to compare currencies.</p>;
  const max = Math.max(0.05, ...rows.map((r) => Math.abs(r.score)));
  return (
    <ul className="space-y-1.5">
      {rows.map((r) => (
        <li key={r.currency} className="grid grid-cols-[3rem_1fr_4rem] items-center gap-2 text-xs">
          <span className="font-medium" title={r.name}>{r.currency}</span>
          <span className="relative h-2 rounded-full bg-white/5">
            <span className={`absolute top-0 h-2 rounded-full ${r.score >= 0 ? "left-1/2 bg-up" : "right-1/2 bg-down"}`}
              style={{ width: `${(Math.abs(r.score) / max) * 50}%` }} />
          </span>
          <span className={`num text-right ${r.score >= 0 ? "text-up" : "text-down"}`}>{r.score >= 0 ? "+" : ""}{r.score.toFixed(2)}%</span>
        </li>
      ))}
    </ul>
  );
}

export function ConditionsCard() {
  const c = usePolling(() => api<ConditionsResp>("/api/intel/conditions"), 300000, "", "intel-conditions");
  const [open, setOpen] = useState<string | null>(null);
  const [period, setPeriod] = useState<"today" | "five_days">("today");
  const d = c.data;
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
      <Card title="What each pair is doing">
        {c.error && !d && <ErrorNote error={c.error} />}
        {!d && !c.error && <Skeleton className="h-60" />}
        {d && (
          <ul className="divide-y divide-line/60">
            {d.pairs.map((p) => {
              const isOpen = open === p.instrument;
              return (
                <li key={p.instrument} className="py-2.5">
                  <button onClick={() => setOpen(isOpen ? null : p.instrument)} aria-expanded={isOpen} className="flex w-full flex-wrap items-center gap-2 text-left">
                    <span className="w-16 font-medium">{p.instrument.replace("_", "/")}</span>
                    {p.labels.map((l) => <Badge key={l} tone={LABEL_TONE[l] ?? "muted"}>{SHORT[l] ?? l}</Badge>)}
                    <span className="ml-auto text-muted">{isOpen ? "−" : "+"}</span>
                  </button>
                  <p className="mt-1 text-sm text-ink/90">{p.headline}</p>
                  {isOpen && (
                    <div className="mt-2 space-y-2">
                      <Bullets items={p.details} />
                      {p.meanings && <div className="space-y-1 rounded-lg border border-line p-2.5 text-xs text-muted">
                        {Object.entries(p.meanings).map(([k, v]) => <p key={k}><span className="font-medium text-ink/80">{SHORT[k] ?? k}:</span> {v}</p>)}
                      </div>}
                      <p className="text-[11px] text-muted">From {p.source === "live" ? "live" : "stored (not live)"} 1-hour, 4-hour and daily candles{p.as_of ? `, last candle ${new Date(p.as_of).toLocaleString()}` : ""}. Labels come from fixed rules, not AI.</p>
                      <div className="flex gap-3">
                        <AskLink q={`Why is ${p.instrument.replace("_", "/")} ${(SHORT[p.primary] ?? "").toLowerCase()} right now?`} />
                        <Link href={`/markets/${p.instrument}`} className="text-xs text-muted hover:underline">Chart →</Link>
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Card>
      <Card title="Currency strength" right={
        <div className="flex gap-1 text-xs">
          {(["today", "five_days"] as const).map((k) => (
            <button key={k} onClick={() => setPeriod(k)} aria-pressed={period === k}
              className={`rounded-md px-2 py-0.5 ${period === k ? "bg-accent/20 text-accent-2" : "text-muted"}`}>{k === "today" ? "Today" : "5 days"}</button>
          ))}
        </div>}>
        {!d && <Skeleton className="h-40" />}
        {d && <div className="space-y-3">
          <p className="text-sm">{period === "today" ? d.strength.today_text : d.strength.five_days_text}</p>
          <StrengthBars rows={d.strength[period]} />
          <More label="How is this worked out?"><p className="text-xs text-muted">{d.strength.how}</p></More>
          {!d.strength.live && <p className="text-xs text-warn">Some prices weren&apos;t live.</p>}
        </div>}
      </Card>
    </div>
  );
}

// ---------- strategy health ----------
const fmt = (n: number | null | undefined, digits = 2, suffix = "") => (n == null ? "–" : `${n.toFixed(digits)}${suffix}`);

export function HealthCard() {
  const h = usePolling(() => api<{ strategies: HealthRow[]; note: string }>("/api/intel/health"), 120000, "", "intel-health");
  const [open, setOpen] = useState<string | null>(null);
  const d = h.data;
  return (
    <Card title="Strategy health" right={<span className="text-xs text-muted">compared with each Lab test</span>}>
      {h.error && !d && <ErrorNote error={h.error} />}
      {!d && !h.error && <Skeleton className="h-24" />}
      {d && d.strategies.length === 0 && <p className="text-sm text-muted">No strategy has traded yet. Health checks start once a switched-on strategy closes trades.</p>}
      {d && d.strategies.length > 0 && (
        <ul className="divide-y divide-line/60">
          {d.strategies.map((s) => {
            const key = `${s.strategy}:${s.instrument}:${s.source}`;
            const isOpen = open === key;
            const m = s.metrics;
            return (
              <li key={key} className="py-2.5">
                <button onClick={() => setOpen(isOpen ? null : key)} aria-expanded={isOpen} className="flex w-full flex-wrap items-center gap-2 text-left text-sm">
                  <Badge tone={STATUS_TONE[s.status] ?? "muted"}>{s.status_text}</Badge>
                  <span className="font-medium">{s.strategy_name}</span><span className="text-muted">{s.pair}</span>
                  <Badge tone={s.source === "real" ? "warn" : "muted"}>{s.source === "paper" ? "Paper" : s.source === "practice" ? "Practice" : "REAL MONEY"}</Badge>
                  <span className="ml-auto text-xs text-muted">{m.trades} trade{m.trades === 1 ? "" : "s"} {isOpen ? "−" : "+"}</span>
                </button>
                <p className="mt-1 text-sm text-ink/90">{s.summary}</p>
                {s.reasons.length > 0 && <Bullets items={s.reasons} tone="text-ink/80" />}
                {s.recommendation && <p className="mt-1 rounded-lg border border-warn/30 bg-warn/10 p-2 text-sm text-warn">{s.recommendation}</p>}
                {s.activity && (
                  <p className={`mt-1 text-xs ${s.activity.flag ? "rounded-lg border border-warn/30 bg-warn/10 p-2 text-warn" : "text-muted"}`}>
                    Activity: {s.activity.text}
                    {Object.keys(s.activity.outcomes).length > 0 && <> Outcomes: {Object.entries(s.activity.outcomes).map(([k, v]) => `${k.replace("_", " ")} ${v}`).join(", ")}.</>}
                    {s.activity.top_blockers.length > 0 && <> Most common blocks: {s.activity.top_blockers.map(([k, v]) => `${k} (${v})`).join(", ")}.</>}
                  </p>)}
                {isOpen && (
                  <div className="mt-2 space-y-3 text-xs">
                    <div className="-mx-4 overflow-x-auto sm:mx-0">
                      <table className="w-full min-w-[420px]">
                        <thead><tr className="text-left text-muted"><th className="px-4 py-1 font-medium sm:pl-0">Measure</th><th className="px-2 text-right font-medium">{s.source === "paper" ? "Paper" : s.source === "practice" ? "Practice" : "Real money"}</th><th className="px-4 text-right font-medium sm:pr-0">Lab test (simulation)</th></tr></thead>
                        <tbody className="num">
                          <tr><td className="px-4 sm:pl-0">Trades</td><td className="px-2 text-right">{m.trades}</td><td className="px-4 text-right sm:pr-0">{s.lab?.trades ?? "–"}</td></tr>
                          <tr><td className="px-4 sm:pl-0">Win rate</td><td className="px-2 text-right">{fmt(m.win_rate, 1, "%")}</td><td className="px-4 text-right sm:pr-0">{fmt(s.lab?.win_rate, 1, "%")}</td></tr>
                          <tr><td className="px-4 sm:pl-0">Average per trade (R)</td><td className="px-2 text-right">{fmt(m.avg_r)}</td><td className="px-4 text-right sm:pr-0">{fmt(s.lab?.expectancy_r)}</td></tr>
                          <tr><td className="px-4 sm:pl-0">Profit factor</td><td className="px-2 text-right">{fmt(m.profit_factor)}</td><td className="px-4 text-right sm:pr-0">{fmt(s.lab?.profit_factor)}</td></tr>
                          <tr><td className="px-4 sm:pl-0">Average win / loss</td><td className="px-2 text-right">{fmt(m.avg_win_usd)} / {fmt(m.avg_loss_usd)} $</td><td className="px-4 text-right sm:pr-0">–</td></tr>
                          <tr><td className="px-4 sm:pl-0">Total</td><td className="px-2 text-right">{fmt(m.total_usd)} $</td><td className="px-4 text-right sm:pr-0">–</td></tr>
                          <tr><td className="px-4 sm:pl-0">Biggest fall (R)</td><td className="px-2 text-right">{fmt(m.max_drawdown_r)}</td><td className="px-4 text-right sm:pr-0">–</td></tr>
                          <tr><td className="px-4 sm:pl-0">Costs</td><td className="px-2 text-right">{fmt(m.costs_usd)} $</td><td className="px-4 text-right sm:pr-0">–</td></tr>
                          <tr><td className="px-4 sm:pl-0">Losses in a row (most / now)</td><td className="px-2 text-right">{m.max_losing_streak ?? "–"} / {m.current_losing_streak ?? "–"}</td><td className="px-4 text-right sm:pr-0">–</td></tr>
                        </tbody>
                      </table>
                    </div>
                    <p className="text-muted">R is the amount risked on a trade: +0.20R means an average gain of a fifth of what was risked. Profit factor is money won divided by money lost (above 1 means more won than lost).</p>
                    {s.by_condition.length > 0 && <div>
                      <p className="font-medium text-muted">By market condition when the trade opened</p>
                      <ul>{s.by_condition.map((c) => <li key={c.condition}>{SHORT[c.condition] ?? (c.condition === "unknown" ? "Not recorded" : c.condition)}: {c.trades} trades{c.enough ? `, won ${c.win_rate}%, average ${c.avg_r >= 0 ? "+" : ""}${c.avg_r.toFixed(2)}R` : `. ${c.note}`}</li>)}</ul>
                    </div>}
                    <AskLink q={`Is my ${s.strategy_name} strategy on ${s.pair} actually working? Explain the evidence and what we still don't know.`} />
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {d && <p className="mt-3 text-xs text-muted">{d.note}</p>}
    </Card>
  );
}

// ---------- trade explanation (decision journal) ----------
export function DecisionExplain({ id }: { id: number }) {
  const [d, setD] = useState<{ explain: Explain; outcome_text: string; blocked_by: string[] } | null>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  useEffect(() => {
    api<{ explain: Explain; outcome_text: string; blocked_by: string[] }>(`/api/intel/decisions/${id}/explain`).then(setD)
      .catch((e) => setErr(e instanceof ApiError ? e : new ApiError(0, "Failed")));
  }, [id]);
  if (err) return <ErrorNote error={err} />;
  if (!d) return <Skeleton className="h-24" />;
  const e = d.explain;
  return (
    <div className="mt-2 space-y-2 rounded-xl border border-line bg-bg/40 p-3 text-sm">
      <p className="font-medium">{e.headline}</p>
      <p className="text-xs text-muted">{d.outcome_text}{d.blocked_by.length ? ` Stopped by: ${d.blocked_by.join("; ")}` : ""}</p>
      <p>{e.meaning}</p>
      <div><p className="text-xs font-medium text-muted">Why?</p><p>{e.why}</p></div>
      <div><p className="text-xs font-medium text-up">What supports it</p><Bullets items={e.supports} /></div>
      <div><p className="text-xs font-medium text-down">What could go wrong</p><Bullets items={e.could_fail} /></div>
      <div><p className="text-xs font-medium text-muted">Risk</p><p>{e.risk_text}</p></div>
      <p className="text-xs text-muted">{e.news_text}</p>
      <More label="Prices and numbers">
        <ul className="num grid gap-1 text-xs sm:grid-cols-2">
          <li>Action: {e.action} {e.pair}</li><li>Price when decided: {e.price ?? "–"}</li>
          <li>Entry: {e.entry ?? "–"}</li><li>Stop loss: {e.stop}{e.stop_pips != null ? ` (${e.stop_pips} pips away)` : ""}</li>
          <li>Take profit: {e.target ?? "–"}{e.target_pips != null ? ` (${e.target_pips} pips away)` : ""}</li>
          <li>Size: {e.units.toLocaleString()} units</li><li>At risk: ${e.risk_usd.toFixed(2)}{e.risk_pct != null ? ` (${e.risk_pct}%)` : ""}</li>
          <li>Money: {e.account_source}</li>
        </ul>
        {e.evidence && <p className="mt-2 text-xs">{e.evidence}</p>}
        <p className="mt-2 text-xs text-muted">{e.confidence_text}</p>
        {e.rebuilt_note && <p className="mt-1 text-xs text-warn">{e.rebuilt_note}</p>}
      </More>
      <p className="text-xs text-muted">{e.disclaimer}</p>
      <AskLink q={`Explain trade decision ${id} to me like a beginner.`} />
    </div>
  );
}

// ---------- trade review (closed trades) ----------
export function TradeReview({ id }: { id: number }) {
  const [r, setR] = useState<Review | null>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  useEffect(() => {
    api<Review>(`/api/intel/positions/${id}/review`).then(setR).catch((e) => setErr(e instanceof ApiError ? e : new ApiError(0, "Failed")));
  }, [id]);
  if (err) return <ErrorNote error={err} />;
  if (!r) return <Skeleton className="h-20" />;
  return (
    <div className="space-y-2 rounded-xl border border-line bg-bg/40 p-3 text-sm">
      <p className="font-medium">{r.headline}</p>
      <p><span className="text-muted">Why it was entered: </span>{r.why_entered} {r.expected}</p>
      <p><span className="text-muted">What happened: </span>{r.what_happened} {r.why_closed}</p>
      {r.execution && <p className="text-xs text-muted">{r.execution}{r.costs ? ` ${r.costs}` : ""}</p>}
      <p className="rounded-lg bg-white/5 p-2">{r.lesson}</p>
      <p className="text-[11px] text-muted">{r.source_text}</p>
      <AskLink q={`Why did my trade ${id} ${r.headline.includes("loss") ? "lose" : "win"}? Explain it simply.`} />
    </div>
  );
}

// ---------- risk explainer ----------
export type RiskInput = { risk_per_trade_pct: number; max_daily_loss_pct: number; max_weekly_loss_pct: number;
  max_drawdown_pct: number; max_open_positions: number; max_leverage: number };

export function RiskExplainer({ values }: { values: RiskInput }) {
  const [out, setOut] = useState<{ equity: number; source_text: string; lines: { name: string; text: string }[]; note: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const key = JSON.stringify(values);
  useEffect(() => {
    const t = setTimeout(() => {
      api<typeof out>("/api/intel/risk/explain", { method: "POST", body: key })
        .then((r) => { setOut(r); setErr(null); })
        .catch((e) => setErr(e instanceof ApiError ? e.message : "Couldn't explain these numbers"));
    }, 400);
    return () => clearTimeout(t);
  }, [key]);
  return (
    <div className="rounded-xl border border-accent/30 bg-accent/5 p-3 text-sm">
      <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-accent-2">What these settings mean for you</p>
      {err && <p className="text-xs text-down">{err}</p>}
      {!out && !err && <Skeleton className="h-16" />}
      {out && <>
        <ul className="space-y-1.5">
          {out.lines.slice(0, 2).map((l) => <li key={l.name}><span className="font-medium">{l.name}: </span>{l.text}</li>)}
          {out.lines.filter((l) => l.name === "Daily loss limit").map((l) => <li key={l.name}><span className="font-medium">{l.name}: </span>{l.text}</li>)}
        </ul>
        <div className="mt-2"><More label="Leverage, margin and the other limits">
          <ul className="space-y-1.5">{out.lines.filter((l, i) => i >= 2 && l.name !== "Daily loss limit").map((l) => <li key={l.name}><span className="font-medium">{l.name}: </span>{l.text}</li>)}</ul>
        </More></div>
        <p className="mt-2 text-[11px] text-muted">Based on your current equity of ${out.equity.toLocaleString(undefined, { maximumFractionDigits: 2 })} ({out.source_text}). {out.note} Nothing changes until you press Save.</p>
      </>}
    </div>
  );
}
