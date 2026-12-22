"use client";
import Link from "next/link";
import { DecisionExplain, HealthCard, TradeReview } from "@/components/intel";
import { Fragment, useEffect, useState } from "react";
import { CONTROLS_EVENT } from "@/components/Controls";
import { SignalsCard } from "@/components/SignalsCard";
import { TradeIdeasCard } from "@/components/TradeIdeas";
import { WatchlistCard } from "@/components/Watchlist";
import { SafeSection } from "@/components/SafeSection";
import { StopSuggestionsCard } from "@/components/StopSuggestions";
import { ChooseStrategy } from "@/components/ChooseStrategy";
import { LimitOrdersCard } from "@/components/LimitOrders";
import { MemoryView, PlanView } from "@/components/TradePlan";
import { VerdictBadge } from "@/components/lab";
import { Badge, Button, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError, BrokerAccounts, brokerInfo, decimals, decisionOdds, DecisionRow, Eligible, oddsText, PositionRow, TradePlan, TradingOverview } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const usd = (x: number | null | undefined) => (x === null || x === undefined ? "–" : `${x < 0 ? "-" : ""}$${Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const tone = (x: number | null | undefined) => (x === null || x === undefined || x === 0 ? "" : x > 0 ? "text-up" : "text-down");

function Stat({ label, value, cls = "" }: { label: string; value: string; cls?: string }) {
  return <div className="rounded-xl border border-line bg-panel p-3"><p className="text-xs text-muted">{label}</p><p className={`num mt-1 text-lg font-semibold ${cls}`}>{value}</p></div>;
}

export default function TradingPage() {
  const ov = usePolling(() => api<TradingOverview>("/api/trading/overview"), 5000, "", "trading-overview");
  const decisions = usePolling(() => api<{ items: DecisionRow[] }>("/api/trading/decisions?limit=30"), 15000, "", "decisions-30");
  const closed = usePolling(() => api<{ items: PositionRow[] }>("/api/trading/positions?status=closed&limit=30"), 15000, "", "closed-30");
  const eligible = usePolling(() => api<{ items: Eligible[] }>("/api/trading/eligible"), 60000, "", "eligible");
  const brokers = usePolling(() => api<BrokerAccounts>("/api/brokers"), 60000, "", "broker-accounts");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [openDecision, setOpenDecision] = useState<number | null>(null);
  const [openReview, setOpenReview] = useState<number | null>(null);
  const d = ov.data;
  const bi = brokerInfo(d?.broker.name);
  const live = !!bi?.live;
  const refreshOverview = ov.refresh;
  useEffect(() => {
    window.addEventListener(CONTROLS_EVENT, refreshOverview);
    return () => window.removeEventListener(CONTROLS_EVENT, refreshOverview);
  }, [refreshOverview]);

  const act = async (fn: () => Promise<unknown>, ok: string | ((r: unknown) => { ok: boolean; text: string })) => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fn();
      setMsg(typeof ok === "string" ? { ok: true, text: ok } : ok(r));
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Request failed" });
    } finally {
      setBusy(false);
      ov.refresh(); decisions.refresh(); closed.refresh(); eligible.refresh(); brokers.refresh();
      window.dispatchEvent(new Event(CONTROLS_EVENT));
    }
  };
  const post = (path: string, body: object = {}) => api(path, { method: "POST", body: JSON.stringify(body) });

  const setMode = (mode: "paper" | "analysis_only") => {
    const text = mode === "paper"
      ? (live ? `Start REAL-MONEY trading? Enabled strategies will open real trades with your real money at ${bi?.title ?? "your broker"} when the risk engine approves them. You can lose money.`
        : d?.broker.name === "signals" ? "Start sending signals? When a strategy that passed the Lab finds a trade and the risk checks approve it, you get a signal to place yourself at your broker. Nothing is sent to any broker."
        : d?.broker.real_broker ? `Start practice trading? Enabled strategies will send demo orders to your ${bi?.title ?? "broker"} demo account. No real money is used.`
        : "Start paper trading? When an enabled strategy finds a trade and the risk engine approves it, it waits for your Approve (unless you switched automatic trading on). Trades are SIMULATED at live prices; no real money is used.")
      : "Stop trading? No new trades will open. Open positions are still managed until they close.";
    if (window.confirm(text)) act(() => post("/api/system/mode", { mode }), mode === "paper" ? "Trading is on." : "Back to analysis only.");
  };
  const closeOne = (p: PositionRow) => {
    if (window.confirm(`Close ${p.direction === 1 ? "buy" : "sell"} ${p.instrument.replace("_", "/")} at the current price?`))
      act(() => post(`/api/trading/positions/${p.id}/close`, { confirm: true }), "Position closed.");
  };
  const closeAll = () => {
    const t = window.prompt("This closes ALL open positions at the current price. Type CLOSE ALL to confirm.");
    if (t !== null) act(() => post("/api/trading/positions/close-all", { confirm_text: t }), (r) => {
      const res = r as { closed: unknown[]; failed: { instrument: string; error: string }[] };
      if (!res.failed?.length) return { ok: true, text: `Closed ${res.closed.length} position(s).` };
      return { ok: false, text: `Closed ${res.closed.length}. Still open: ${res.failed.map((f) => `${f.instrument.replace("_", "/")} (${f.error})`).join("; ")}` };
    });
  };

  if (ov.error && !d) return <ErrorNote error={ov.error} />;
  if (!d) return <Skeleton className="h-96" />;
  const a = d.account;
  const deployedKeys = new Set(d.deployments.filter((x) => x.enabled).map((x) => `${x.strategy}:${x.instrument}`));

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">{live ? `Real-Money Trading (${bi?.title})` : d.broker.real_broker ? `Practice Trading (${bi?.title ?? "broker"})` : d.broker.name === "signals" ? "Signals" : "Paper Trading"}</h1>
          <p className="text-sm text-muted">{d.label}</p>
        </div>
        <div className="flex gap-2">
          {d.controls.mode === "paper"
            ? <Button variant="ghost" disabled={busy} onClick={() => setMode("analysis_only")}>{live ? "Stop real-money trading" : d.broker.real_broker ? "Stop practice trading" : d.broker.name === "signals" ? "Stop signals" : "Stop paper trading"}</Button>
            : <Button disabled={busy} onClick={() => setMode("paper")}>{live ? "Start real-money trading" : d.broker.real_broker ? "Start practice trading" : d.broker.name === "signals" ? "Start signals" : "Start paper trading"}</Button>}
          {d.controls.mode === "paper" && !d.controls.new_trades_enabled && !d.controls.emergency_stop &&
            <Button variant="ghost" disabled={busy} onClick={() => act(() => post("/api/system/new-trades", { on: true }), "New trades are on.")}>Allow new trades</Button>}
        </div>
      </div>

      {msg && <p className={`rounded-xl border p-3 text-sm ${msg.ok ? "border-up/30 bg-up/10 text-up" : "border-down/30 bg-down/10 text-down"}`}>{msg.text}</p>}
      {d.broker.reconcile_issues.length > 0 && (
        <div className="rounded-xl border border-down/40 bg-down/10 p-3 text-sm text-down">
          <p className="font-medium">Broker and platform records do not match. New trades were switched off.</p>
          <ul className="mt-1 list-disc pl-5">{d.broker.reconcile_issues.map((i) => <li key={i}>{i}</li>)}</ul>
          <p className="mt-1 text-xs text-ink/80">Check the trades in your broker account, fix the cause, then switch new trades back on.</p>
        </div>
      )}
      {d.broker.real_broker && d.broker.error && <p className="rounded-xl border border-down/40 bg-down/10 p-3 text-sm text-down">{bi?.title ?? "Broker"} problem: {d.broker.error} New trades are blocked until the connection is healthy.</p>}
      {d.controls.emergency_stop && <p className="rounded-xl border border-down/40 bg-down/10 p-3 text-sm text-down">Emergency stop is ON. No new trades will open, and any trade still open is closed at the market price (retried every few minutes if it fails).</p>}

      <div className={`rounded-xl border p-3 text-sm ${d.runner.running ? "border-up/30 bg-up/10" : "border-warn/30 bg-warn/10"}`}>
        <p className={d.runner.running ? "text-up" : "text-warn"}>
          {d.runner.running ? `Runner active (last cycle ${d.runner.seconds_ago}s ago).`
            : d.runner.last_seen ? `Runner not seen for ${Math.round((d.runner.seconds_ago ?? 0) / 60)} min. Trades are not being managed.` : "Runner has not started yet."}
        </p>
        {!d.runner.running && <p className="mt-1 text-xs text-ink/80">Start it on your PC: in the backend folder run <code>python -m app.trading.runner</code> (see README). Or run one cycle now to test.</p>}
        {d.runner.message && d.runner.message !== "OK" && <p className="mt-1 text-xs text-muted">Last note: {d.runner.message}</p>}
        <button disabled={busy} onClick={() => act(() => post("/api/trading/cycle"), "Cycle finished.")} className="mt-2 text-xs text-accent-2 underline disabled:opacity-50">Run one cycle now</button>
      </div>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label={a.simulated ? "Balance (simulated)" : `Balance (${bi?.title ?? "broker"} ${live ? "real money" : "demo"})`} value={usd(a.balance)} />
        <Stat label="Equity" value={usd(a.equity)} />
        <Stat label="Open P/L" value={usd(a.unrealised)} cls={tone(a.unrealised)} />
        <Stat label="Today" value={usd(a.today_pnl)} cls={tone(a.today_pnl)} />
        <Stat label="This week" value={usd(a.week_pnl)} cls={tone(a.week_pnl)} />
        <Stat label="Drawdown" value={`${a.drawdown_pct.toFixed(2)}%`} cls={a.drawdown_pct > 0 ? "text-warn" : ""} />
        <Stat label="Margin used" value={usd(a.margin_used)} />
        <Stat label="Open positions" value={String(a.open_positions)} />
      </div>
      {a.prices_missing_for.length > 0 && <p className="text-xs text-warn">No live price for {a.prices_missing_for.join(", ")}; their open P/L is not included.</p>}

      <Card title="Broker">
        {(() => {
          const accs = (brokers.data?.accounts ?? []).filter((x) => x.environment === "practice");
          const liveAccs = brokers.data?.live_unlocked ? (brokers.data.accounts ?? []).filter((x) => x.environment === "live") : [];
          const usingServer = d.broker.name === "oanda_practice" && !(brokers.data?.accounts ?? []).some((x) => x.active);
          const choices: { key: string; title: string; hint: string; on: boolean; body: object; ok: string; ask: string; live?: boolean; signals?: boolean }[] = [
            { key: "paper", title: "Simulated (paper)", hint: "Fills simulated at live prices", on: d.broker.name === "paper", body: { broker: "paper" },
              ok: "Now using simulated fills.", ask: "Go back to simulated fills inside the platform? Only allowed with no open positions." },
            { key: "signals", title: "Signals only", hint: "You place each trade yourself", on: d.broker.name === "signals", body: { broker: "signals" },
              ok: "Signals only is on. New trades are off until you switch them on.", ask: "", signals: true },
            ...accs.map((x) => ({
              key: `acc-${x.id}`, title: x.label || `${x.title} demo`, hint: `${x.title} demo ${x.account_id}`, on: x.active, body: { broker: x.broker, account: x.id },
              ok: `Now using ${x.label || x.account_id}.`,
              ask: `Use your ${x.title} demo account ${x.label || x.account_id}? Approved trades will be sent to ${x.title} as real demo orders (no real money). Only allowed with no open positions. New trades stay off until you switch them on.`,
            })),
            ...liveAccs.map((x) => ({
              key: `live-${x.id}`, title: x.label || `${x.title} real money`, hint: `REAL MONEY ${x.title} ${x.account_id}`, on: x.active, body: { broker: x.broker, account: x.id },
              ok: `Now using your REAL-MONEY account ${x.label || x.account_id}. New trades are off until you switch them on.`, ask: "", live: true,
            })),
            ...(brokers.data?.server_account ? [{
              key: "server", title: "OANDA practice (server)", hint: "The account set on the server", on: usingServer, body: { broker: "oanda_practice" },
              ok: "Now using the OANDA practice account.",
              ask: "Use the OANDA PRACTICE account set on the server? Approved trades will be sent to OANDA as real demo orders (no real money). Only allowed with no open positions. New trades stay off until you switch them on.",
            }] : []),
          ];
          return (
            <div className="flex flex-wrap items-center gap-3 text-sm">
              {choices.map((c) => (
                <button key={c.key} disabled={busy || c.on} aria-pressed={c.on}
                  onClick={() => {
                    if (c.signals) {
                      const t = window.prompt("Signals only: the bot sends nothing to any broker. You get each signal (pair, buy or sell, entry, stop loss, take profit, size in lots) and place it yourself.\n\nType your trading account's balance in USD, so each signal's size fits it:");
                      const n = t === null ? NaN : Number(t.replace(/[$,\s]/g, ""));
                      if (t !== null && !(n > 0)) setMsg({ ok: false, text: "Type your balance as a number above 0." });
                      else if (n > 0) act(async () => { await api("/api/signals/balance", { method: "PUT", body: JSON.stringify({ balance: n }) }); return post("/api/system/broker", c.body); }, c.ok);
                    } else if (c.live) {
                      const t = window.prompt("This account uses REAL MONEY. Approved trades can lose real money, and losses can be bigger than you expect. Type REAL MONEY to use it.");
                      if (t !== null && t.trim().toUpperCase() === "REAL MONEY") act(() => post("/api/system/broker", c.body), c.ok);
                    } else if (window.confirm(c.ask)) act(() => post("/api/system/broker", c.body), c.ok);
                  }}
                  className={`rounded-xl border px-4 py-2 text-left ${c.on ? (c.live ? "border-warn bg-warn/15" : "border-accent bg-accent/15") : c.live ? "border-warn/40 hover:bg-warn/5" : "border-line hover:bg-white/5"}`}>
                  <span className="block font-medium">{c.title}</span>
                  <span className="block text-xs text-muted">{c.hint}</span>
                </button>
              ))}
              {d.broker.real_broker && <span className="text-xs text-muted">Last healthy check: {d.broker.last_ok ? new Date(d.broker.last_ok).toLocaleTimeString() : "never"}. Reconciled every cycle.</span>}
            </div>
          );
        })()}
        <p className="mt-2 text-xs text-muted">
          {brokers.data && brokers.data.accounts.length === 0 && !brokers.data.server_account
            ? <>To place real demo orders, add your broker demo account in <Link className="underline" href="/settings">Settings</Link>. </>
            : <>Add or remove accounts in <Link className="underline" href="/settings">Settings</Link>. </>}
          {brokers.data?.live_available ? (brokers.data.live_unlocked ? "Real money is on for you." : "Real money is off for you. You can turn it on in Settings.") : "Real-money accounts are not switched on yet."}
        </p>
      </Card>

      <SafeSection name="Trades to approve"><TradeIdeasCard /></SafeSection>
      <SafeSection name="Opportunity watchlist"><WatchlistCard /></SafeSection>
      <StopSuggestionsCard />

      <SignalsCard onBalance={ov.refresh} />

      <Card title="Open positions" right={d.open_positions.length > 0 && <button onClick={closeAll} disabled={busy} className="text-xs text-down underline">Close all</button>}>
        {d.open_positions.length === 0 ? <p className="text-sm text-muted">No open positions.</p> : (
          <div className="-mx-4 overflow-x-auto sm:mx-0">
            <table className="w-full min-w-[720px] text-sm">
              <thead><tr className="border-b border-line text-left text-xs text-muted">
                <th className="px-4 py-1.5 font-medium sm:pl-0">Pair</th><th className="px-2 font-medium">Strategy</th><th className="px-2 text-right font-medium">Units</th>
                <th className="px-2 text-right font-medium">Entry</th><th className="px-2 text-right font-medium">Stop</th><th className="px-2 text-right font-medium">Target</th>
                <th className="px-2 text-right font-medium">Open P/L</th><th className="px-4 sm:pr-0"></th></tr></thead>
              <tbody>
                {d.open_positions.map((p) => {
                  const dp = decimals(p.instrument);
                  return (
                    <tr key={p.id} className="border-b border-line/60 last:border-0">
                      <td className="px-4 py-2 sm:pl-0"><span className={p.direction === 1 ? "text-up" : "text-down"}>{p.direction === 1 ? "Buy" : "Sell"}</span> {p.instrument.replace("_", "/")} {p.simulated ? <Badge>SIM</Badge> : <Badge tone="accent">{bi?.title ?? "Broker"} #{p.broker_trade_id}</Badge>}</td>
                      <td className="px-2 text-xs text-muted">{p.strategy}{p.manage_note && <span className="block text-[11px] text-accent-2" title={p.manage_note}>{p.manage_note.split(". ").filter(Boolean).at(-1)}</span>}</td>
                      <td className="num px-2 text-right">{p.units.toLocaleString()}</td>
                      <td className="num px-2 text-right">{p.entry_price.toFixed(dp)}</td>
                      <td className="num px-2 text-right text-down">{p.stop.toFixed(dp)}</td>
                      <td className="num px-2 text-right text-up">{p.target?.toFixed(dp) ?? "–"}</td>
                      <td className={`num px-2 text-right ${tone(p.unrealised_usd)}`}>{usd(p.unrealised_usd)}</td>
                      <td className="px-4 text-right sm:pr-0"><button disabled={busy} onClick={() => closeOne(p)} className="text-xs text-muted underline hover:text-ink">Close</button></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <LimitOrdersCard />

      <Card title="Strategies">
        <p className="mb-3 text-sm text-muted">Combinations whose latest Lab verdict is <span className="text-up">Promising</span> switch on as proven. Any other strategy can be switched on by your choice (practice only, see below). Win rates come from prices each strategy never saw while it was tuned. R is the amount risked on a trade, so +0.20R means an average gain of a fifth of that.</p>
        {eligible.data?.items.length === 0 && <p className="text-sm text-muted">No Lab results yet. <Link href="/lab" className="text-accent-2 underline">Run a test in the Strategy Lab</Link>.</p>}
        <ul className="divide-y divide-line/60">
          {eligible.data?.items.map((e) => {
            const key = `${e.strategy}:${e.instrument}`;
            const dep = d.deployments.find((x) => `${x.strategy}:${x.instrument}` === key);
            const on = deployedKeys.has(key);
            return (
              <li key={key} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                <span className="min-w-40">{e.strategy_name}</span><span className="text-muted">{e.instrument.replace("_", "/")}</span>
                <VerdictBadge v={e.verdict} />
                <Link href={`/lab/runs/${e.run_id}`} className="text-xs text-accent-2 hover:underline">report</Link>
                {e.tested?.win_rate != null && <span className="w-full text-xs text-muted">{oddsText(e.tested)}</span>}
                {on && dep && (
                  <label className="flex items-center gap-1 text-xs text-muted">AI review
                    <select value={dep.ai_review} disabled={busy} aria-label="AI review mode"
                      onChange={(ev) => act(() => post(`/api/trading/deployments/${dep.id}/ai-review`, { ai_review: ev.target.value }), `AI review set to ${ev.target.value}.`)}
                      className="rounded-md border border-line bg-bg px-1.5 py-1 text-xs text-ink">
                      <option value="off">off</option><option value="advisory">advisory (record only)</option><option value="veto">veto (can block)</option>
                    </select>
                  </label>
                )}
                <span className="ml-auto">
                  {on && dep ? <Button variant="ghost" disabled={busy} onClick={() => act(() => post(`/api/trading/deployments/${dep.id}/disable`), "Strategy switched off.")}>Switch off</Button>
                    : e.eligible ? <Button disabled={busy} onClick={() => act(() => post("/api/trading/deployments", { strategy: e.strategy, instrument: e.instrument }), "Strategy switched on.")}>Switch on</Button>
                    : <span className="flex flex-wrap items-center justify-end gap-2"><span className="text-xs text-muted">{e.why_not}</span>
                      <Button variant="ghost" disabled={busy}
                        onClick={() => { if (window.confirm("Switch this on by your choice? The Lab has not passed it. It trades on paper, demo and signals only, never real money.")) act(() => post("/api/trading/deployments", { strategy: e.strategy, instrument: e.instrument, your_choice: true }), "Switched on by your choice (practice only)."); }}>Use anyway</Button></span>}
                </span>
                {dep?.owner_choice && on && <span className="w-full"><Badge tone="warn">Your choice, not proven: practice only</Badge></span>}
              </li>
            );
          })}
        </ul>
        {/* switched on by choice without any Lab test: not in the list above */}
        {d.deployments.filter((x) => x.enabled && !eligible.data?.items.some((e) => e.strategy === x.strategy && e.instrument === x.instrument)).map((x) => (
          <div key={x.id} className="flex flex-wrap items-center gap-2 border-t border-line/60 py-2 text-sm">
            <span className="min-w-40">{x.strategy_name}</span><span className="text-muted">{x.instrument.replace("_", "/")}</span>
            <Badge tone="warn">{x.owner_choice ? "Your choice, not tested: practice only" : "On"}</Badge>
            <span className="ml-auto"><Button variant="ghost" disabled={busy} onClick={() => act(() => post(`/api/trading/deployments/${x.id}/disable`), "Strategy switched off.")}>Switch off</Button></span>
          </div>
        ))}
        <ChooseStrategy onDone={() => { ov.refresh(); eligible.refresh(); }} />
      </Card>

      <SafeSection name="Strategy health"><HealthCard /></SafeSection>

      <Card title="Decision journal" right={<span className="text-xs text-muted">tap a signal for a plain explanation</span>}>
        {decisions.data?.items.length === 0 && <p className="text-sm text-muted">No decisions yet. They appear when an enabled strategy gives a signal.</p>}
        <ul className="divide-y divide-line/60">
          {decisions.data?.items.map((x) => (
            <li key={x.id} className="py-2 text-sm">
              <button className="flex w-full flex-wrap items-center gap-2 text-left" onClick={() => setOpenDecision(openDecision === x.id ? null : x.id)} aria-expanded={openDecision === x.id}>
                <Badge tone={x.outcome === "approved" ? "up" : x.outcome === "ai_wait" || x.outcome === "unverified" || x.outcome === "proposed" || x.outcome === "limit_order" ? "warn" : x.outcome === "limit_cancelled" ? "muted" : "down"}>{({ approved: "approved", rejected: "risk rejected", ai_rejected: "AI rejected", ai_wait: "AI wait", broker_rejected: "broker rejected", unverified: "not confirmed", no_edge: "no trade: edge not proven", proposed: "waiting for you", limit_order: "limit order", limit_cancelled: "limit order cancelled" } as Record<string, string>)[x.outcome] ?? x.outcome}</Badge>
                {x.ai_decision && <Badge tone="accent">AI: {x.ai_decision}</Badge>}
                <span className={x.direction === 1 ? "text-up" : "text-down"}>{x.direction === 1 ? "Buy" : "Sell"}</span>
                <span>{x.instrument.replace("_", "/")}</span><span className="text-xs text-muted">{x.strategy}</span>
                <span className="ml-auto text-xs text-muted">{new Date(x.time).toLocaleString()}</span>
              </button>
              <p className="mt-1 text-xs text-muted">{x.reason}</p>
              {oddsText(decisionOdds(x)) && <p className="mt-0.5 text-xs text-accent-2">{oddsText(decisionOdds(x))}</p>}
              {openDecision === x.id && (x.proposal as { plan?: TradePlan } | null)?.plan && <PlanView plan={(x.proposal as { plan: TradePlan }).plan} />}
              {openDecision === x.id && <DecisionExplain id={x.id} />}
              {openDecision === x.id && x.ai_record && (
                <div className="mt-2 rounded-lg border border-accent/30 bg-accent/5 p-2.5 text-xs">
                  <p className="font-medium text-accent-2">AI review{x.ai_record.confidence !== undefined ? ` · confidence ${Math.round(x.ai_record.confidence * 100)}%` : ""}</p>
                  {x.ai_record.error ? <p className="mt-1 text-warn">{x.ai_record.error}</p> : <>
                    <p className="mt-1 text-ink/90">{x.ai_record.reasoning}</p>
                    {x.ai_record.evidence_for?.length ? <p className="mt-1 text-up/90">For: {x.ai_record.evidence_for.join("; ")}</p> : null}
                    {x.ai_record.evidence_against?.length ? <p className="mt-1 text-down">Against: {x.ai_record.evidence_against.join("; ")}</p> : null}
                    {x.ai_record.invalidation && <p className="mt-1 text-muted">Invalidation: {x.ai_record.invalidation}</p>}
                    {x.ai_record.missing_data?.length ? <p className="mt-1 text-muted">Missing data: {x.ai_record.missing_data.join("; ")}</p> : null}
                  </>}
                </div>
              )}
              {openDecision === x.id && (
                <ul className="mt-2 grid gap-1 text-xs sm:grid-cols-2" aria-label="Safety checks">
                  {x.checks.map((c) => <li key={c.name} className={c.passed ? "text-up/90" : "text-down"}>{c.passed ? "✓" : "✕"} {c.name}: <span className="text-muted">{c.detail}</span></li>)}
                </ul>
              )}
            </li>
          ))}
        </ul>
      </Card>

      <Card title="Closed trades" right={<Link href="/analytics" className="text-xs text-accent-2 hover:underline">Analytics</Link>}>
        {closed.data?.items.length === 0 && <p className="text-sm text-muted">No closed trades yet.</p>}
        {closed.data && closed.data.items.length > 0 && (
          <div className="-mx-4 overflow-x-auto sm:mx-0">
            <table className="w-full min-w-[680px] text-sm">
              <thead><tr className="border-b border-line text-left text-xs text-muted">
                <th className="px-4 py-1.5 font-medium sm:pl-0">Closed</th><th className="px-2 font-medium">Pair</th><th className="px-2 font-medium">Strategy</th>
                <th className="px-2 font-medium">Exit</th><th className="px-2 text-right font-medium">MFE/MAE</th><th className="px-2 text-right font-medium">R</th><th className="px-2 text-right font-medium">P/L</th><th className="px-4 sm:pr-0"></th></tr></thead>
              <tbody>
                {closed.data.items.map((p) => (
                  <Fragment key={p.id}>
                  <tr className="border-b border-line/60 last:border-0">
                    <td className="px-4 py-1.5 text-xs sm:pl-0">{p.closed_at && new Date(p.closed_at).toLocaleString()}</td>
                    <td className="px-2"><span className={p.direction === 1 ? "text-up" : "text-down"}>{p.direction === 1 ? "Buy" : "Sell"}</span> {p.instrument.replace("_", "/")}</td>
                    <td className="px-2 text-xs text-muted">{p.strategy}</td>
                    <td className="px-2 text-xs text-muted">{p.exit_reason}</td>
                    <td className="num px-2 text-right text-xs text-muted">{p.mfe_pips}/{p.mae_pips}p</td>
                    <td className={`num px-2 text-right ${tone(p.r)}`}>{p.r?.toFixed(2)}</td>
                    <td className={`num px-2 text-right ${tone(p.pnl_usd)}`}>{usd(p.pnl_usd)}</td>
                    <td className="px-4 text-right sm:pr-0"><button onClick={() => setOpenReview(openReview === p.id ? null : p.id)} aria-expanded={openReview === p.id} className="text-xs text-accent-2 underline">{openReview === p.id ? "Hide" : "What happened?"}</button></td>
                  </tr>
                  {openReview === p.id && <tr><td colSpan={8} className="px-4 py-2 sm:px-0"><MemoryView memory={p.memory} exitQ={p.exit_quality} /><TradeReview id={p.id} /></td></tr>}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
