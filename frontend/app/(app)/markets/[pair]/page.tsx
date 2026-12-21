"use client";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useState } from "react";
import { alignmentLabel, BiasBadge, CandidateCard, ChecksList, StatusBadge } from "@/components/analysis";
import TimeframeLadder from "@/components/TimeframeLadder";
import { Badge, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, CandlesResponse, CustomMethod, decimals, PairAnalysis, PriceLevel, StrategyInfo, StrategySignals } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const CandleChart = dynamic(() => import("@/components/CandleChart"), { ssr: false });
const TFS = ["M1", "M5", "M15", "M30", "H1", "H4", "D", "W"] as const;
const REFRESH: Record<string, number> = { M1: 10000, M5: 15000, M15: 30000, M30: 60000, H1: 60000, H4: 120000, D: 300000, W: 600000 };
const TF_LABEL = { D: "Daily", H4: "4-hour", H1: "1-hour" } as const;

export default function PairPage() {
  const { pair } = useParams<{ pair: string }>();
  const [tf, setTf] = useState<(typeof TFS)[number]>("H1");
  const [showEma, setShowEma] = useState(true);
  const [showZones, setShowZones] = useState(true);
  const load = useCallback(() => api<CandlesResponse>(`/api/market/candles/${pair}?tf=${tf}&count=300`), [pair, tf]);
  const { data, error, loading } = usePolling(load, REFRESH[tf], `${pair}-${tf}`, "candles");
  const analysis = usePolling(() => api<PairAnalysis>(`/api/analysis/${pair}`), 60000, pair, "pair-analysis");
  const shown = data && data.granularity === tf ? data : null;
  const last = shown?.candles.at(-1);
  const q = shown?.quality;
  const a = analysis.data;
  const dp = decimals(pair);
  const tfZones = a && (tf === "D" || tf === "H4" || tf === "H1") ? a.timeframes[tf].zones ?? [] : [];

  // "Show a strategy": built-in strategies and your own (drafts with complete rules too), drawn as Buy/Sell arrows
  const [strat, setStrat] = useState("");
  const builtIn = usePolling(() => api<{ strategies: StrategyInfo[] }>("/api/lab/strategies"), 600000, "", "lab-strategies");
  const mine = usePolling(() => api<{ items: CustomMethod[] }>("/api/lab/custom"), 600000, "", "lab-custom");
  const options: { key: string; name: string; tf: (typeof TFS)[number] }[] = [
    ...(mine.data?.items ?? []).filter((m) => m.plain).map((m) => ({ key: m.key, name: `${m.name}${m.status === "draft" ? " (draft)" : ""}`, tf: "H1" as const })),
    ...(builtIn.data?.strategies ?? []).filter((s) => !s.key.startsWith("custom_"))
      .map((s) => ({ key: s.key, name: s.name, tf: (s.timeframe === "M15" ? "M15" : "H1") as (typeof TFS)[number] })),
  ];
  // refreshed every 5 minutes so a new arrow shows up soon after a 1-hour candle closes
  const loadSig = useCallback(() => (strat
    ? api<StrategySignals>(`/api/lab/custom/signals?strategy=${encodeURIComponent(strat)}&instrument=${pair}&count=500`)
    : Promise.resolve(null)), [strat, pair]);
  const signals = usePolling(loadSig, 300000, `${pair}-${strat}`);
  const sig = strat && signals.data && signals.data.strategy === strat && signals.data.instrument === pair ? signals.data : null;
  const sigErr = strat && !sig ? signals.error?.message ?? null : null;
  const sigBusy = !!strat && !sig && !sigErr;
  const sigTf = (sig?.timeframe ?? "H1") as (typeof TFS)[number];
  const sigTfName = sigTf === "M15" ? "15-minute" : "1-hour";
  const shownMarks = sig && tf === sigTf ? sig.markers : [];
  const lastMark = sig?.markers.at(-1);
  // the newest setup's order: entry, stop and target as lines on the chart
  const levels: PriceLevel[] = sig && tf === sigTf && lastMark ? [
    ...(lastMark.entry != null ? [{ price: lastMark.entry, color: "#a78bfa", title: lastMark.direction === 1 ? "Buy limit" : "Sell limit" }] : []),
    { price: lastMark.stop, color: "#ef4444", title: "Stop" },
    ...(lastMark.target != null ? [{ price: lastMark.target, color: "#22c55e", title: "Target" }] : []),
  ] : [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <Link href="/markets" className="text-xs text-muted hover:text-ink">&larr; Markets</Link>
          <h1 className="text-2xl font-semibold">{pair.replace("_", "/")}</h1>
          {last && <p className="num text-sm text-muted">Last close {last.close.toFixed(dp)} {last.complete ? "" : "(candle still forming)"}</p>}
        </div>
        <div className="flex rounded-xl border border-line bg-panel p-1">
          {TFS.map((t) => (
            <button key={t} onClick={() => setTf(t)}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium ${tf === t ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>{t}</button>
          ))}
        </div>
      </div>

      <Card right={shown && (shown.live ? <Badge tone="up">Live from {shown.source.toUpperCase()}</Badge> : <Badge tone="warn">Stored data, not live</Badge>)}>
        <div className="mb-2 flex flex-wrap gap-4 text-xs text-muted">
          <label className="flex items-center gap-1.5"><input type="checkbox" checked={showEma} onChange={(e) => setShowEma(e.target.checked)} className="accent-accent" />
            <span><span className="text-accent-2">EMA 20</span> / <span className="text-sky-400">EMA 50</span></span></label>
          <label className="flex items-center gap-1.5"><input type="checkbox" checked={showZones} onChange={(e) => setShowZones(e.target.checked)} className="accent-accent" disabled={tfZones.length === 0} />
            <span className="text-warn">Support/resistance</span>{tfZones.length === 0 && <span>(D, H4, H1 only)</span>}</label>
          <label className="flex items-center gap-1.5">
            <span>Show a strategy</span>
            <select value={strat} onChange={(e) => { setStrat(e.target.value); const o = options.find((x) => x.key === e.target.value); if (o) setTf(o.tf); }}
              className="max-w-[14rem] rounded-lg border border-line bg-bg px-2 py-1 text-xs text-ink outline-none focus:border-accent">
              <option value="">None</option>
              {options.map((o) => <option key={o.key} value={o.key}>{o.name}</option>)}
            </select>
          </label>
        </div>
        {strat && (
          <div className="mb-2 text-xs text-muted">
            {sigBusy && <span>Checking the strategy on recent candles...</span>}
            {sigErr && <span className="text-down">{sigErr}</span>}
            {sig && !sigBusy && (
              <span>
                <span className="text-up">▲ Buy</span> / <span className="text-down">▼ Sell</span> where &quot;{sig.name}&quot; played out on {sigTfName} candles:{" "}
                {sig.markers.length} time{sig.markers.length === 1 ? "" : "s"} in the last {sig.candles_checked ?? 0} candles.
                {lastMark && <> Latest: {lastMark.direction === 1 ? "Buy" : "Sell"}{lastMark.entry != null ? ` limit at ${lastMark.entry.toFixed(dp)}` : ""} on {new Date(lastMark.time * 1000).toLocaleString()} (stop {lastMark.stop.toFixed(dp)}{lastMark.target != null ? `, target ${lastMark.target.toFixed(dp)}` : ""}).</>}
                {tf !== sigTf && <span className="text-warn"> Switch to {sigTf} to see the arrows.</span>}
                {" "}{sig.note}
              </span>
            )}
          </div>
        )}
        {error && <ErrorNote error={error} />}
        {shown?.warning && <p className="mb-3 rounded-lg border border-warn/30 bg-warn/10 p-2.5 text-sm text-warn">{shown.warning}</p>}
        {shown && shown.candles.length > 0 && <CandleChart bars={shown.candles} instrument={pair} showEma={showEma} zones={showZones ? tfZones : []} markers={shownMarks} levels={levels} />}
        {shown && shown.candles.length === 0 && <p className="text-sm text-muted">No candles available.</p>}
        {(loading || (!shown && !error)) && <Skeleton className="h-[360px]" />}
      </Card>

      <div className="grid gap-5 lg:grid-cols-2">
        <Card title="Analysis" right={a && <StatusBadge status={a.conditions.status} />}>
          {analysis.error && <ErrorNote error={analysis.error} />}
          {!a && !analysis.error && <Skeleton className="h-48" />}
          {a && (
            <div className="space-y-4">
              <p className="text-sm text-ink/90">{a.summary}</p>
              <div className="-mx-4 overflow-x-auto sm:mx-0">
                <table className="w-full min-w-[460px] text-sm">
                  <thead><tr className="border-b border-line text-left text-xs text-muted">
                    <th className="px-4 py-1.5 font-medium sm:pl-0">TF</th><th className="px-2 font-medium">Bias</th><th className="px-2 font-medium">Market</th>
                    <th className="px-2 text-right font-medium">RSI</th><th className="px-2 text-right font-medium">ATR</th><th className="px-4 font-medium sm:pr-0">Structure</th></tr></thead>
                  <tbody>
                    {(["D", "H4", "H1"] as const).map((t) => {
                      const x = a.timeframes[t];
                      return (
                        <tr key={t} className="border-b border-line/60 last:border-0">
                          <td className="whitespace-nowrap px-4 py-2 sm:pl-0">{TF_LABEL[t]}</td>
                          {x.ok ? <>
                            <td className="px-2"><BiasBadge bias={x.bias} /></td>
                            <td className="whitespace-nowrap px-2 text-muted">{x.regime?.regime} <span className="num text-xs">ADX {x.regime?.adx}</span></td>
                            <td className="num px-2 text-right">{x.rsi}</td>
                            <td className="num px-2 text-right">{x.atr_pips}p</td>
                            <td className="px-4 text-xs text-muted sm:pr-0">{x.structure?.highs}/{x.structure?.lows}{x.break_of_structure ? ` · ${x.break_of_structure} break` : ""}</td>
                          </> : <td colSpan={5} className="px-2 text-xs text-warn">{x.reason}</td>}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="text-xs text-muted">{alignmentLabel(a.alignment)}. HH/HL = higher highs and higher lows (uptrend); LH/LL = lower highs and lower lows (downtrend).</p>
              {a.timeframes.H1.ok && (
                <div className="grid grid-cols-2 gap-3 text-sm">
                  <div><p className="text-xs text-muted">1h support</p><p className="num">{a.timeframes.H1.support ? `${a.timeframes.H1.support.mid.toFixed(dp)} (×${a.timeframes.H1.support.touches})` : "None found"}</p></div>
                  <div><p className="text-xs text-muted">1h resistance</p><p className="num">{a.timeframes.H1.resistance ? `${a.timeframes.H1.resistance.mid.toFixed(dp)} (×${a.timeframes.H1.resistance.touches})` : "None found"}</p></div>
                </div>
              )}
            </div>
          )}
        </Card>

        <Card title="Trade conditions">
          {a ? <ChecksList checks={a.conditions.checks} /> : !analysis.error && <Skeleton className="h-48" />}
        </Card>
      </div>

      <Card title="All timeframes (weekly to 1-minute)">
        <TimeframeLadder pair={pair} />
      </Card>

      {a && (
        <Card title="Opportunity candidates">
          <p className="mb-3 text-xs text-muted">{a.disclaimer}</p>
          {a.candidates.length === 0
            ? <p className="text-sm text-muted">No setup matches the rules right now. Waiting is a valid decision.</p>
            : <div className="grid gap-3 lg:grid-cols-2">{a.candidates.map((c) => <CandidateCard key={c.setup} c={c} instrument={pair} />)}</div>}
        </Card>
      )}

      {q && (
        <Card title={`Data quality check (${tf})`}>
          <div className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
            <div><p className="text-xs text-muted">Result</p>{q.ok ? <Badge tone="up">Passed</Badge> : <Badge tone="warn">Issues found</Badge>}</div>
            <div><p className="text-xs text-muted">Candles</p><p className="num">{q.total}</p></div>
            <div><p className="text-xs text-muted">Duplicates removed</p><p className="num">{q.duplicates_removed}</p></div>
            <div><p className="text-xs text-muted">Bad candles removed</p><p className="num">{q.bad_bars_removed}</p></div>
          </div>
          {q.gap_count > 0 && (
            <details className="mt-3 text-sm">
              <summary className="cursor-pointer text-warn">{q.gap_count} gap(s) outside weekend closures</summary>
              <ul className="num mt-2 space-y-1 text-xs text-muted">{q.gaps.map((g) => <li key={g}>{g}</li>)}</ul>
            </details>
          )}
          <p className="mt-3 text-xs text-muted">Volume from a single provider is its tick count, not the whole Forex market&apos;s volume.</p>
        </Card>
      )}
    </div>
  );
}
