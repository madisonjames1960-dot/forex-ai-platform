"use client";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { fmtR, JobProgress, LabDiagnosisPanel, num, VerdictBadge } from "@/components/lab";
import { LearnFromVideo } from "@/components/learn-video";
import { Button, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError, Coverage, Job, LabDiagnosis, StrategyInfo } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { useJobDriver } from "@/lib/useJobDriver";

const MAJORS = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "USD_CHF", "NZD_USD"];
const YEARS = [1, 2, 3, 5];

function Toggle({ on, label, onClick }: { on: boolean; label: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={on}
      className={`rounded-lg border px-3 py-1.5 text-xs ${on ? "border-accent bg-accent/15 text-accent-2" : "border-line text-muted hover:text-ink"}`}>{label}</button>
  );
}

function NumField({ label, value, onChange, step, min, max, hint }: {
  label: string; value: number; onChange: (v: number) => void; step: number; min: number; max: number; hint?: string;
}) {
  return (
    <label className="block text-sm">
      <span className="text-ink/90">{label}</span>
      <input type="number" value={value} step={step} min={min} max={max} onChange={(e) => onChange(Number(e.target.value))}
        className="num mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2 outline-none focus:border-accent" />
      {hint && <span className="mt-0.5 block text-xs text-muted">{hint}</span>}
    </label>
  );
}

const isActive = (j: Job) => j.status === "queued" || j.status === "running";

export default function LabPage() {
  const strategies = usePolling(() => api<{ strategies: StrategyInfo[] }>("/api/lab/strategies"), 600000, "", "lab-strategies");
  const coverage = usePolling(() => api<{ coverage: Coverage[] }>("/api/lab/data"), 30000, "", "lab-data");
  // Every 3 s while a job is waiting or running, otherwise every minute (each look reads the database).
  const [jobsFast, setJobsFast] = useState(true);
  const jobs = usePolling(() => api<{ jobs: Job[] }>("/api/lab/jobs?limit=15").then((d) => {
    setJobsFast(d.jobs.some(isActive));
    return d;
  }), jobsFast ? 3000 : 60000, "", "lab-jobs");
  const active = jobs.data?.jobs.filter(isActive) ?? [];
  const working = useJobDriver(active.length > 0, jobs.refresh);
  const lastBacktest = jobs.data?.jobs.find((j) => j.kind === "backtest" && j.status === "done");
  const result = usePolling(() => (lastBacktest ? api<Job>(`/api/lab/jobs/${lastBacktest.id}`) : Promise.resolve(null)), 600000, String(lastBacktest?.id ?? "none"));

  const [PAIRS, setPAIRS] = useState<string[]>(MAJORS); // your instruments (Settings -> Instruments)
  const [syncPairs, setSyncPairs] = useState<string[]>(MAJORS);
  const [syncYears, setSyncYears] = useState(5);
  const [syncTf, setSyncTf] = useState<"H1" | "M15">("H1");
  const [btPairs, setBtPairs] = useState<string[]>(MAJORS);
  useEffect(() => {
    api<{ instruments: { instrument: string }[] }>("/api/market/instruments")
      .then((r) => { const l = r.instruments.map((x) => x.instrument); if (l.length) { setSyncPairs(l); setBtPairs(l); } })
      .catch(() => {});
    api<{ instruments: { instrument: string }[] }>("/api/market/instruments?all=true")  // testing any priced instrument is not permission to trade it
      .then((r) => { const l = r.instruments.map((x) => x.instrument); if (l.length) setPAIRS(l); })
      .catch(() => {});
  }, []);
  const [btStrats, setBtStrats] = useState<string[] | null>(null);
  const [btYears, setBtYears] = useState(5);
  const [risk, setRisk] = useState(0.5);
  const [slip, setSlip] = useState(0.5);
  const [comm, setComm] = useState(0);
  const [commLot, setCommLot] = useState(0);
  const diag = usePolling(() => api<LabDiagnosis>("/api/lab/diagnosis"), 600000, "", "lab-diagnosis");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const allStrats = useMemo(() => strategies.data?.strategies.map((s) => s.key) ?? [], [strategies.data]);
  const chosenStrats = btStrats ?? allStrats;

  const flip = (list: string[], v: string) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  const post = async (path: string, body: object, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await api(path, { method: "POST", body: JSON.stringify(body) });
      setMsg({ ok: true, text: ok });
      jobs.refresh();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Request failed" });
    } finally {
      setBusy(false);
    }
  };
  const cancel = async (id: number) => {
    try { await api(`/api/lab/jobs/${id}/cancel`, { method: "POST" }); } catch { /* shown by job status */ }
    jobs.refresh();
  };
  const covBy = Object.fromEntries((coverage.data?.coverage ?? []).filter((c) => c.timeframe === syncTf).map((c) => [c.instrument, c]));
  const res = result.data?.result;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Strategy Lab</h1>
        <p className="text-sm text-muted">Test strategies on years of real history, with costs, on data they never saw while being tuned.</p>
      </div>
      <p className="rounded-xl border border-accent/30 bg-accent/10 p-3 text-sm text-ink/90">
        Every result here is a historical simulation, not a promise. The best verdict is &quot;Promising&quot;, which only means the strategy has earned a place in paper trading (Phase 4).
      </p>
      {msg && <p className={`rounded-xl border p-3 text-sm ${msg.ok ? "border-up/30 bg-up/10 text-up" : "border-down/30 bg-down/10 text-down"}`}>{msg.text}</p>}
      {jobs.error && <ErrorNote error={jobs.error} />}
      {active.length > 0 && (
        <div className="space-y-2">
          {active.map((j) => <JobProgress key={j.id} job={j} onCancel={() => cancel(j.id)} />)}
          <p className="text-xs text-muted">{working ? "Working on it now. Keep this page open for the fastest progress." : "Waiting a moment before the next step."} With the page closed, the 5-minute scheduler continues the job.</p>
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        <Card title="1. Historical data">
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted">Candles:</span>
            <Toggle on={syncTf === "H1"} label="1-hour" onClick={() => { setSyncTf("H1"); setSyncYears(5); }} />
            <Toggle on={syncTf === "M15"} label="15-minute (for SLP)" onClick={() => { setSyncTf("M15"); setSyncYears(Math.min(syncYears, 3)); }} />
          </div>
          {coverage.error && <ErrorNote error={coverage.error} />}
          {!coverage.data && !coverage.error && <Skeleton className="h-40" />}
          {coverage.data && (
            <table className="w-full text-sm">
              <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1.5 font-medium">Pair</th><th className="font-medium">From</th><th className="text-right font-medium">Candles</th><th className="text-right font-medium">Real spread</th></tr></thead>
              <tbody>
                {PAIRS.map((p) => {
                  const c = covBy[p];
                  return (
                    <tr key={p} className="border-b border-line/60 last:border-0">
                      <td className="py-1.5">{p.replace("_", "/")}</td>
                      <td className="text-muted">{c ? new Date(c.first).toLocaleDateString() : "None"}</td>
                      <td className="num text-right">{c ? c.candles.toLocaleString() : 0}</td>
                      <td className="num text-right text-muted">{c ? `${Math.round((c.with_spread / c.candles) * 100)}%` : "–"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          <div className="mt-4 space-y-3">
            <div className="flex flex-wrap gap-2">{PAIRS.map((p) => <Toggle key={p} on={syncPairs.includes(p)} label={p.replace("_", "/")} onClick={() => setSyncPairs(flip(syncPairs, p))} />)}</div>
            <div className="flex flex-wrap items-center gap-2 text-sm"><span className="text-muted">Years:</span>{YEARS.filter((y) => syncTf === "H1" || y <= 3).map((y) => <Toggle key={y} on={syncYears === y} label={String(y)} onClick={() => setSyncYears(y)} />)}</div>
            <Button disabled={busy || syncPairs.length === 0} onClick={() => post("/api/lab/data/sync", { instruments: syncPairs, years: syncYears, timeframe: syncTf }, "History download started. It continues if you leave this page.")}>
              Download history
            </Button>
            <p className="text-xs text-muted">{syncTf === "H1"
              ? "Only new candles are downloaded if a pair already has history. 5 years of 7 pairs is about 220,000 candles."
              : "SLP is tested on 15-minute candles, so download these before testing it. There are 4 times more of them: 3 years of one pair is about 75,000 candles, so pick only the pairs you will trade (for example gold and 2 majors)."}</p>
          </div>
        </Card>

        <Card title="2. Run a validation test">
          {!strategies.data && <Skeleton className="h-40" />}
          {strategies.data && (
            <div className="space-y-4">
              <div>
                <p className="mb-1.5 text-xs text-muted">Strategies</p>
                <div className="flex flex-wrap gap-2">{strategies.data.strategies.map((s) => <Toggle key={s.key} on={chosenStrats.includes(s.key)} label={s.name} onClick={() => setBtStrats(flip(chosenStrats, s.key))} />)}</div>
              </div>
              <div>
                <p className="mb-1.5 text-xs text-muted">Pairs</p>
                <div className="flex flex-wrap gap-2">{PAIRS.map((p) => <Toggle key={p} on={btPairs.includes(p)} label={p.replace("_", "/")} onClick={() => setBtPairs(flip(btPairs, p))} />)}</div>
              </div>
              <div className="flex flex-wrap items-center gap-2 text-sm"><span className="text-muted">Years:</span>{YEARS.map((y) => <Toggle key={y} on={btYears === y} label={String(y)} onClick={() => setBtYears(y)} />)}</div>
              <div className="grid grid-cols-3 gap-3">
                <NumField label="Risk %" value={risk} onChange={setRisk} step={0.05} min={0.05} max={2} hint="per trade" />
                <NumField label="Slippage" value={slip} onChange={setSlip} step={0.1} min={0} max={50} hint="pips (gold: 0.01 each)" />
                <NumField label="Commission" value={comm} onChange={setComm} step={0.5} min={0} max={20} hint="$ per 100k/side" />
                <NumField label="Commission per lot" value={commLot} onChange={setCommLot} step={0.5} min={0} max={50} hint="$ per lot/side (gold lot = 100 oz)" />
              </div>
              <Button disabled={busy || chosenStrats.length === 0 || btPairs.length === 0}
                onClick={() => post("/api/lab/backtests", { strategies: chosenStrats, instruments: btPairs, years: btYears, risk_pct: risk, slippage_pips: slip, commission_per_100k: comm, commission_per_lot: commLot },
                  `Test started: ${chosenStrats.length} strategies × ${btPairs.length} pairs.`)}>
                Start test
              </Button>
              <p className="text-xs text-muted">Each candle&apos;s real spread is charged when known. All 7 × 7 takes a few minutes on the free server.</p>
            </div>
          )}
        </Card>
      </div>

      <LearnFromVideo onStrategiesChanged={strategies.refresh} />

      <Card title="3. Latest results" right={lastBacktest && <span className="text-xs text-muted">Test #{lastBacktest.id} · {lastBacktest.finished_at ? new Date(lastBacktest.finished_at).toLocaleString() : ""}</span>}>
        {!lastBacktest && <p className="text-sm text-muted">No finished tests yet.</p>}
        {res?.notes && res.notes.length > 0 && <ul className="mb-3 space-y-1 text-sm text-warn">{res.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
        {res?.runs && (
          <div className="-mx-4 overflow-x-auto sm:mx-0">
            <table className="w-full min-w-[640px] text-sm">
              <thead><tr className="border-b border-line text-left text-xs text-muted">
                <th className="px-4 py-2 font-medium sm:pl-0">Strategy</th><th className="px-2 font-medium">Pair</th><th className="px-2 font-medium">Verdict</th>
                <th className="px-2 text-right font-medium">Unseen trades</th><th className="px-2 text-right font-medium">Expectancy</th>
                <th className="px-2 text-right font-medium">Profit factor</th><th className="px-4 text-right font-medium sm:pr-0">Walk-forward</th></tr></thead>
              <tbody>
                {res.runs.map((r) => (
                  <tr key={r.run_id} className="border-b border-line/60 last:border-0 hover:bg-white/[0.02]">
                    <td className="px-4 py-2 sm:pl-0"><Link href={`/lab/runs/${r.run_id}`} className="hover:text-accent-2">{r.strategy_name}</Link></td>
                    <td className="px-2">{r.instrument.replace("_", "/")}</td>
                    <td className="px-2"><VerdictBadge v={r.verdict} /></td>
                    <td className="num px-2 text-right">{r.oos_trades}</td>
                    <td className={`num px-2 text-right ${(r.oos_expectancy_r ?? 0) > 0 ? "text-up" : "text-down"}`}>{fmtR(r.oos_expectancy_r)}</td>
                    <td className="num px-2 text-right">{num(r.oos_profit_factor)}</td>
                    <td className="num px-4 text-right sm:pr-0">{fmtR(r.wf_expectancy_r)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-2 text-xs text-muted">&quot;Unseen&quot; = the last 30% of history, never used to choose settings. Expectancy is the average result per trade in R (1R = the amount risked). Tap a strategy for the full report.</p>
          </div>
        )}
      </Card>

      {diag.data && diag.data.total > 0 && (
        <Card title="Why tests pass or fail"><LabDiagnosisPanel d={diag.data} /></Card>)}
      <Card title="Strategies">
        {strategies.data?.strategies.map((s) => (
          <div key={s.key} className="border-b border-line/60 py-2 last:border-0">
            <p className="text-sm font-medium">{s.name} <span className="text-xs text-muted">{s.custom ? `learned from a video · version ${s.version.slice(1)}` : `v${s.version}`} · {s.timeframe}</span></p>
            <p className="text-sm text-muted">{s.description}</p>
          </div>
        ))}
      </Card>

      <Card title="Job history">
        {jobs.data?.jobs.length === 0 && <p className="text-sm text-muted">No jobs yet.</p>}
        <ul className="divide-y divide-line/60 text-sm">
          {jobs.data?.jobs.map((j) => (
            <li key={j.id} className="flex flex-wrap items-center gap-2 py-2">
              <span>#{j.id} {j.kind === "backtest" ? "Backtest" : "History download"}</span>
              <span className={`text-xs ${j.status === "done" ? "text-up" : j.status === "failed" ? "text-down" : "text-muted"}`}>{j.status}</span>
              {j.error && <span className="text-xs text-down">{j.error}</span>}
              <span className="ml-auto text-xs text-muted">{new Date(j.created_at).toLocaleString()}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
