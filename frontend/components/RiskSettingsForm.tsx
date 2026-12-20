"use client";
import { useEffect, useState } from "react";
import { api, ApiError, RiskSettingsT } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { RiskExplainer } from "./intel";
import { Button, ErrorNote, Skeleton } from "./ui";

type Resp = { settings: RiskSettingsT; bounds: Record<string, [number, number]>; sessions: string[] };

const FIELDS: [keyof RiskSettingsT, string, string, number][] = [
  ["risk_per_trade_pct", "Risk per trade", "% of equity", 0.05],
  ["max_daily_loss_pct", "Daily loss limit", "% (day starts 17:00 New York)", 0.1],
  ["max_weekly_loss_pct", "Weekly loss limit", "%", 0.1],
  ["max_drawdown_pct", "Max drawdown", "% from peak equity", 0.5],
  ["max_open_positions", "Max open positions", "trades", 1],
  ["max_positions_per_currency", "Max positions per currency", "e.g. USD", 1],
  ["min_reward_risk", "Minimum reward:risk", "target vs stop", 0.1],
  ["min_stop_pips", "Minimum stop", "pips", 1],
  ["max_leverage", "Max leverage", ":1", 1],
  ["max_total_risk_pct", "Total open risk", "% — all open trades to their stops", 0.1],
  ["max_correlated_risk_pct", "Correlated risk", "% — trades leaning the same way on a currency", 0.1],
  ["max_slippage_stop_pct", "Max price move since signal", "% of the stop distance", 5],
  ["min_stop_atr", "Minimum stop vs volatility", "× ATR (0 = off)", 0.1],
  ["max_losing_streak", "Pause after losses in a row", "trades", 1],
  ["streak_pause_hours", "Pause length", "hours", 1],
  ["weekend_cutoff_hours", "No new trades before the weekend", "hours before Friday close (0 = off)", 0.5],
  ["min_demo_trades", "Demo trades needed before real money", "per strategy and pair", 1],
];
const MGMT: [keyof RiskSettingsT, string, string, number][] = [
  ["be_at_r", "Move stop to entry at", "R in profit (0 = off)", 0.1],
  ["trail_atr", "Trailing stop distance", "× ATR behind the best price (0 = off)", 0.1],
  ["partial_at_r", "Take part of the profit at", "R (0 = off)", 0.1],
  ["partial_pct", "How much to take off", "%", 5],
];
const DOWN = new Set(["min_reward_risk", "min_stop_pips", "min_stop_atr", "streak_pause_hours", "weekend_cutoff_hours", "min_demo_trades"]);

export default function RiskSettingsForm() {
  const r = usePolling(() => api<Resp>("/api/risk/settings"), 3600000, "", "risk-settings");
  const [form, setForm] = useState<RiskSettingsT | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (r.data && !form) setForm(r.data.settings); // eslint-disable-line react-hooks/set-state-in-effect
  }, [r.data, form]);

  if (r.error) return <ErrorNote error={r.error} />;
  if (!r.data || !form) return <Skeleton className="h-64" />;
  const saved = r.data.settings;
  const looser = FIELDS.filter(([k]) => {
    const down = DOWN.has(k as string);
    return down ? (form[k] as number) < (saved[k] as number) : (form[k] as number) > (saved[k] as number);
  }).map(([, label]) => label);
  if (saved.block_when_calendar_unknown && !form.block_when_calendar_unknown) looser.push("News block when calendar unknown");

  const save = async () => {
    if (looser.length && !window.confirm(`These changes LOOSEN risk limits:\n\n- ${looser.join("\n- ")}\n\nSave anyway? The change is recorded in the activity log.`)) return;
    setBusy(true);
    setMsg(null);
    try {
      const body = { ...form };
      delete body.updated_at;
      delete body.updated_by;
      delete body.disabled_strategies;
      const out = await api<{ settings: RiskSettingsT }>("/api/risk/settings", { method: "PUT", body: JSON.stringify(body) });
      setForm(out.settings);
      r.refresh();
      setMsg({ ok: true, text: "Risk settings saved." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Save failed" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-3">
        {FIELDS.map(([k, label, hint, step]) => {
          const [lo, hi] = r.data!.bounds[k as string] ?? [0, 100];
          return (
            <label key={k} className="block text-sm">
              <span className="text-ink/90">{label}</span>
              <input type="number" step={step} min={lo} max={hi} value={form[k] as number}
                onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })}
                className="num mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2 outline-none focus:border-accent" />
              <span className="text-xs text-muted">{hint} · {lo}–{hi}</span>
            </label>
          );
        })}
      </div>
      <div className="rounded-xl border border-line p-3">
        <p className="text-sm font-medium">Managing open trades</p>
        <p className="mb-3 text-xs text-muted">Protects profit after a trade opens. Stops only ever move to less risk. R = the amount risked on the trade.
          The Lab&apos;s results do not include these rules.</p>
        <div className="grid gap-3 sm:grid-cols-2">
          {MGMT.map(([k, label, hint, step]) => {
            const [lo, hi] = r.data!.bounds[k as string] ?? [0, 100];
            return (
              <label key={k} className="block text-sm">
                <span className="text-ink/90">{label}</span>
                <input type="number" step={step} min={lo} max={hi} value={form[k] as number}
                  onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })}
                  className="num mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2 outline-none focus:border-accent" />
                <span className="text-xs text-muted">{hint}</span>
              </label>
            );
          })}
        </div>
        <label className="mt-3 flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1 accent-accent" checked={form.close_before_weekend}
            onChange={(e) => setForm({ ...form, close_before_weekend: e.target.checked })} />
          <span>Close all trades before the weekend <span className="block text-xs text-muted">In the last 30 minutes before Friday&apos;s close (17:00 New York), so a Monday price jump can&apos;t skip past your stop.</span></span>
        </label>
      </div>
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" className="mt-1 accent-accent" checked={form.block_when_calendar_unknown}
          onChange={(e) => setForm({ ...form, block_when_calendar_unknown: e.target.checked })} />
        <span>Block new trades when the economic calendar is not connected <span className="block text-xs text-muted">Safer. Turn off only if you accept unknown news risk.</span></span>
      </label>
      <div>
        <p className="mb-1.5 text-sm">Allowed sessions</p>
        <div className="flex flex-wrap gap-2">
          {r.data.sessions.map((s) => {
            const on = form.allowed_sessions.includes(s);
            return <button key={s} type="button" aria-pressed={on}
              onClick={() => setForm({ ...form, allowed_sessions: on ? form.allowed_sessions.filter((x) => x !== s) : [...form.allowed_sessions, s] })}
              className={`rounded-lg border px-3 py-1.5 text-xs ${on ? "border-accent bg-accent/15 text-accent-2" : "border-line text-muted"}`}>{s}</button>;
          })}
        </div>
      </div>
      <RiskExplainer values={{ risk_per_trade_pct: form.risk_per_trade_pct, max_daily_loss_pct: form.max_daily_loss_pct,
        max_weekly_loss_pct: form.max_weekly_loss_pct, max_drawdown_pct: form.max_drawdown_pct,
        max_open_positions: form.max_open_positions, max_leverage: form.max_leverage }} />
      {looser.length > 0 && <p className="text-xs text-warn">Loosening: {looser.join(", ")}</p>}
      {msg && <p className={`text-sm ${msg.ok ? "text-up" : "text-down"}`}>{msg.text}</p>}
      <div className="flex items-center gap-3">
        <Button onClick={save} disabled={busy}>{busy ? "Saving..." : "Save risk settings"}</Button>
        {saved.updated_by && <span className="text-xs text-muted">Last changed by {saved.updated_by}{saved.updated_at ? ` on ${new Date(saved.updated_at).toLocaleString()}` : ""}</span>}
      </div>
      <StrategySwitches off={saved.disabled_strategies ?? []} onChange={r.refresh} />
      <p className="text-xs text-muted">The risk engine checks every trade against these limits and sizes it itself. Nothing else in the platform, including the AI, can change these values.</p>
    </div>
  );
}

function StrategySwitches({ off, onChange }: { off: string[]; onChange: () => void }) {
  const el = usePolling(() => api<{ items: { strategy: string; strategy_name: string }[] }>("/api/trading/eligible"), 3600000, "", "eligible");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const names = new Map<string, string>();
  (el.data?.items ?? []).forEach((x) => names.set(x.strategy, x.strategy_name));
  off.forEach((k) => { if (!names.has(k)) names.set(k, k); });
  if (names.size === 0) return null;
  const flip = async (strategy: string, enabled: boolean) => {
    setBusy(true);
    setErr("");
    try {
      await api("/api/risk/strategy-switch", { method: "PUT", body: JSON.stringify({ strategy, enabled }) });
      onChange();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Could not change the switch");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div>
      <p className="mb-1.5 text-sm">Strategy switches <span className="text-xs text-muted">— off = no new trades from it on any pair (open trades keep their stops)</span></p>
      <div className="flex flex-wrap gap-2">
        {[...names.entries()].map(([k, name]) => {
          const on = !off.includes(k);
          return <button key={k} type="button" aria-pressed={on} disabled={busy}
            onClick={() => { if (on || window.confirm(`Switch ${name} back on? This is recorded in the activity log.`)) flip(k, !on); }}
            className={`rounded-lg border px-3 py-1.5 text-xs ${on ? "border-accent bg-accent/15 text-accent-2" : "border-down/50 text-down line-through"}`}>{name}: {on ? "on" : "off"}</button>;
        })}
      </div>
      {err && <p className="mt-1 text-sm text-down">{err}</p>}
    </div>
  );
}
