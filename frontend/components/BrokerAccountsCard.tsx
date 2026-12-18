"use client";
import { useState } from "react";
import { api, ApiError, BrokerAccount, BrokerAccounts } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { Badge, Button, Card, Dot, ErrorNote, Skeleton } from "./ui";

const input = "w-full rounded-xl border border-line bg-bg px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none";

// Your own broker accounts. The token is sent once, stored encrypted, and never shown again.
export default function BrokerAccountsCard() {
  const list = usePolling(() => api<BrokerAccounts>("/api/brokers"), 60000, "", "broker-accounts");
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ account_id: "", token: "", label: "", environment: "practice" as "practice" | "live" });
  const [unlock, setUnlock] = useState({ open: false, password: "", confirm_text: "" });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const d = list.data;

  const run = async (fn: () => Promise<string>) => {
    setBusy(true);
    setMsg(null);
    try {
      setMsg({ ok: true, text: await fn() });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Request failed" });
    } finally {
      setBusy(false);
      list.refresh();
    }
  };

  const connect = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const r = await api<BrokerAccount & { foreign_trades: number }>("/api/brokers", {
        method: "POST", body: JSON.stringify({ kind: "oanda", ...form }),
      });
      setForm({ account_id: "", token: "", label: "", environment: "practice" });
      setOpen(false);
      const extra = r.foreign_trades > 0 ? ` Note: it already has ${r.foreign_trades} open trade(s) made outside this app. The bot leaves them alone.` : "";
      return `Connected ${r.label || r.account_id} (${r.currency ?? "?"}). Choose it on the Trading page to use it.${extra}`;
    });
  };
  const check = (a: BrokerAccount) => run(async () => {
    const r = await api<BrokerAccount & { ok: boolean }>(`/api/brokers/${a.id}/check`, { method: "POST" });
    if (!r.ok) throw new ApiError(400, r.check_error || "The check failed.");
    return `${a.label || a.account_id} is working.`;
  });
  const remove = (a: BrokerAccount) => {
    const t = a.active
      ? `Remove ${a.label || a.account_id}? The bot is using it now, so you will go back to simulated (paper) trading. Your trades at OANDA are not touched.`
      : `Remove ${a.label || a.account_id}? The saved token is deleted. Your account at OANDA is not touched.`;
    if (window.confirm(t)) run(async () => {
      await api(`/api/brokers/${a.id}`, { method: "DELETE" });
      return "Account removed.";
    });
  };

  const turnOn = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      await api("/api/system/live-unlock", { method: "POST", body: JSON.stringify({ password: unlock.password, confirm_text: unlock.confirm_text }) });
      setUnlock({ open: false, password: "", confirm_text: "" });
      return "Real money is on for you. Pick your real-money account on the Trading page.";
    });
  };
  const turnOff = () => {
    if (window.confirm("Turn real money off? No new real trades will open. Any open real trades are still managed and you can still close them.")) run(async () => {
      await api("/api/system/live-lock", { method: "POST" });
      return "Real money is off.";
    });
  };

  return (
    <Card title="Broker accounts" right={!open && <button onClick={() => setOpen(true)} className="text-xs text-accent-2 underline">Add account</button>}>
      {list.error && <ErrorNote error={list.error} />}
      {!d ? <Skeleton className="h-16" /> : (
        <div className="space-y-3">
          {d.accounts.length === 0 && !open && (
            <p className="text-sm text-muted">
              {d.server_account ? "The bot uses the OANDA account set on the server. You can also add your own here." : "No account yet. Add your OANDA demo (practice) account so the bot can place real demo orders for you."}
            </p>
          )}
          {d.accounts.map((a) => (
            <div key={a.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-line p-3 text-sm">
              <Dot on={!a.check_error} />
              <div className="min-w-0 flex-1">
                <p className="font-medium">{a.label || "OANDA account"} <span className="num text-muted">{a.account_id}</span></p>
                <p className="text-xs text-muted">OANDA {a.environment === "practice" ? "demo" : "real money"} · {a.currency ?? "?"} · token {a.token_hint}</p>
                {a.check_error && <p className="text-xs text-down">Last check failed: {a.check_error}</p>}
              </div>
              {a.environment === "practice" ? <Badge tone="accent">Demo</Badge> : <Badge tone="warn">Real money</Badge>}
              {a.active && <Badge tone="up">In use</Badge>}
              <button disabled={busy} onClick={() => check(a)} className="text-xs text-accent-2 underline disabled:opacity-50">Check</button>
              <button disabled={busy} onClick={() => remove(a)} className="text-xs text-down underline disabled:opacity-50">Remove</button>
            </div>
          ))}
          {open && (
            <form onSubmit={connect} className="space-y-3 rounded-xl border border-line p-3">
              <p className="text-sm font-medium">Add an OANDA account</p>
              {d.live_available && (
                <div className="flex gap-2 text-sm">
                  {(["practice", "live"] as const).map((env) => (
                    <button key={env} type="button" onClick={() => setForm({ ...form, environment: env })} aria-pressed={form.environment === env}
                      className={`rounded-lg border px-3 py-1.5 ${form.environment === env ? (env === "live" ? "border-warn bg-warn/15" : "border-accent bg-accent/15") : "border-line"}`}>
                      {env === "practice" ? "Demo" : "Real money"}
                    </button>
                  ))}
                </div>
              )}
              <p className="text-xs text-muted">
                In OANDA, open your {form.environment === "live" ? "real (live)" : "practice"} account, then My Account, Manage API Access, and create a token. Your account number looks like {form.environment === "live" ? "001-001-1234567-001" : "101-004-1234567-001"}.
              </p>
              <label className="block text-xs text-muted">Account number
                <input className={`${input} mt-1`} required value={form.account_id} onChange={(e) => setForm({ ...form, account_id: e.target.value.trim() })} placeholder="101-004-1234567-001" autoComplete="off" />
              </label>
              <label className="block text-xs text-muted">API token
                <input className={`${input} mt-1`} required type="password" value={form.token} onChange={(e) => setForm({ ...form, token: e.target.value.trim() })} autoComplete="off" />
              </label>
              <label className="block text-xs text-muted">Name (optional)
                <input className={`${input} mt-1`} maxLength={80} value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} placeholder="My demo" />
              </label>
              <p className="text-xs text-muted">The token is checked with OANDA, then stored encrypted. It is never shown again.</p>
              <div className="flex gap-2">
                <Button type="submit" disabled={busy}>{busy ? "Checking..." : "Connect"}</Button>
                <Button type="button" variant="ghost" onClick={() => setOpen(false)} disabled={busy}>Cancel</Button>
              </div>
            </form>
          )}
          {!d.live_available ? <p className="text-xs text-muted">Real-money accounts are not switched on yet.</p> : (
            <div className="space-y-2 rounded-xl border border-warn/30 bg-warn/5 p-3 text-sm">
              <p className="font-medium">Real money: {d.live_unlocked ? <span className="text-warn">on</span> : "off"}</p>
              {d.live_unlocked && d.live_problem && <p className="text-xs text-warn">{d.live_problem}</p>}
              {d.live_unlocked && <p className="text-xs text-muted">For real money, risk per trade must be 0.25% or less and the daily loss limit 1% or less. If anything looks wrong at OANDA, the emergency stop switches on by itself.</p>}
              {d.live_unlocked ? (
                <Button variant="ghost" onClick={turnOff} disabled={busy}>Turn real money off</Button>
              ) : !unlock.open ? (
                <button onClick={() => setUnlock({ ...unlock, open: true })} className="text-xs text-warn underline">Turn real money on</button>
              ) : (
                <form onSubmit={turnOn} className="space-y-2">
                  <p className="text-xs text-ink/80">
                    With real money, the bot places real trades with your money at OANDA. You can lose money, sometimes more than one trade&apos;s planned risk when prices jump. Past results do not promise future results. You stay responsible for every trade made on your account. The same risk limits and the emergency stop still apply.
                  </p>
                  <label className="block text-xs text-muted">Your password
                    <input className={`${input} mt-1`} type="password" required value={unlock.password} onChange={(e) => setUnlock({ ...unlock, password: e.target.value })} autoComplete="current-password" />
                  </label>
                  <label className="block text-xs text-muted">Type REAL MONEY to confirm
                    <input className={`${input} mt-1`} required value={unlock.confirm_text} onChange={(e) => setUnlock({ ...unlock, confirm_text: e.target.value })} autoComplete="off" />
                  </label>
                  <div className="flex gap-2">
                    <Button type="submit" disabled={busy}>Turn on</Button>
                    <Button type="button" variant="ghost" onClick={() => setUnlock({ open: false, password: "", confirm_text: "" })} disabled={busy}>Cancel</Button>
                  </div>
                </form>
              )}
            </div>
          )}
          {msg && <p className={`text-sm ${msg.ok ? "text-up" : "text-down"}`}>{msg.text}</p>}
        </div>
      )}
    </Card>
  );
}
