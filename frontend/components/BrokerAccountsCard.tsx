"use client";
import RealUnproven from "@/components/RealUnproven";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, BrokerAccount, BrokerAccounts, BrokerKind } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { Badge, Button, Card, Dot, ErrorNote, Skeleton } from "./ui";

const input = "w-full rounded-xl border border-line bg-bg px-3 py-2 text-sm text-ink focus:border-accent focus:outline-none";
type Env = "practice" | "live";
const KIND_NAMES: Record<BrokerKind, string> = { oanda: "OANDA", capital: "Capital.com", exness: "Exness", metaapi: "MetaTrader 4/5", ctrader: "cTrader" };

// Your own broker accounts. Keys and passwords are sent once and never shown again.
export default function BrokerAccountsCard() {
  const list = usePolling(() => api<BrokerAccounts>("/api/brokers"), 60000, "", "broker-accounts");
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<BrokerKind>("oanda");
  const [env, setEnv] = useState<Env>("practice");
  const [form, setForm] = useState({ account_id: "", token: "", label: "" });
  const [mt, setMt] = useState({ platform: "mt5" as "mt4" | "mt5", login: "", password: "", server: "", label: "" });
  const [cap, setCap] = useState({ identifier: "", api_key: "", password: "", account_id: "", label: "" });
  const [ex, setEx] = useState({ account_id: "", api_key: "", private_key: "", gateway: "https://api.exness.com", label: "" });
  const [unlock, setUnlock] = useState({ open: false, password: "", confirm_text: "" });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const d = list.data;
  const kinds = (Object.keys(KIND_NAMES) as BrokerKind[]).filter((k) => k === "oanda" || d?.kinds?.[k]);
  const hidden = (["metaapi", "ctrader"] as BrokerKind[]).filter((k) => d && !d.kinds?.[k]);

  // The chat assistant can send people here with ?add=<broker> (it never takes keys in chat).
  useEffect(() => {
    if (typeof window === "undefined" || !d) return;
    const want = new URLSearchParams(window.location.search).get("add") as BrokerKind | null;
    if (want && (want === "oanda" || d.kinds?.[want])) queueMicrotask(() => { setKind(want); setOpen(true); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [!!d]);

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

  // Back from cTrader's page: the address holds ?code=...&state=... Finish once, then clean the address.
  const done = useRef(false);
  useEffect(() => {
    if (done.current || typeof window === "undefined") return;
    const q = new URLSearchParams(window.location.search);
    const code = q.get("code"), state = q.get("state"), err = q.get("error");
    if (!state && !err) return;
    done.current = true;
    window.history.replaceState(null, "", window.location.pathname);
    if (err || !code || !state) {
      setMsg({ ok: false, text: "cTrader did not give access. Press Connect cTrader to try again." });
      return;
    }
    run(async () => {
      const r = await api<{ accounts: BrokerAccount[]; skipped: string[] }>("/api/brokers/ctrader/finish", {
        method: "POST", body: JSON.stringify({ code, state }),
      });
      const names = r.accounts.map((a) => a.label || a.account_id).join(", ");
      const skip = r.skipped.length ? ` Not added: ${r.skipped.join(", ")}.` : "";
      return `${names ? `Connected ${names}. Choose one on the Trading page to use it.` : "No account was added."}${skip}`;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const connect = (e: React.FormEvent) => {
    e.preventDefault();
    if (kind === "ctrader") {
      run(async () => {
        const r = await api<{ url: string }>("/api/brokers/ctrader/start");
        window.location.href = r.url;
        return "Opening cTrader...";
      });
      return;
    }
    run(async () => {
      const r = kind === "metaapi"
        ? await api<BrokerAccount & { foreign_trades: number; connecting?: boolean }>("/api/brokers/metaapi", {
          method: "POST", body: JSON.stringify({ environment: env, ...mt }),
        })
        : kind === "capital"
        ? await api<BrokerAccount & { foreign_trades: number; connecting?: boolean }>("/api/brokers/capital", {
          method: "POST", body: JSON.stringify({ environment: env, ...cap }),
        })
        : kind === "exness"
        ? await api<BrokerAccount & { foreign_trades: number; connecting?: boolean }>("/api/brokers/exness", {
          method: "POST", body: JSON.stringify({ environment: env, ...ex }),
        })
        : await api<BrokerAccount & { foreign_trades: number; connecting?: boolean }>("/api/brokers", {
          method: "POST", body: JSON.stringify({ kind: "oanda", environment: env, ...form }),
        });
      setForm({ account_id: "", token: "", label: "" });
      setMt({ platform: "mt5", login: "", password: "", server: "", label: "" });
      setCap({ identifier: "", api_key: "", password: "", account_id: "", label: "" });
      setEx({ account_id: "", api_key: "", private_key: "", gateway: "https://api.exness.com", label: "" });
      setOpen(false);
      if (r.connecting) return `Added ${r.label || r.account_id}. MetaTrader is still connecting to your broker; this can take a few minutes. Press Check later.`;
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
      ? `Remove ${a.label || a.account_id}? The bot is using it now, so you will go back to simulated (paper) trading. Your trades at the broker are not touched.`
      : `Remove ${a.label || a.account_id}? The saved access is deleted. Your account at the broker is not touched.`;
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
              {d.server_account ? "The bot uses the OANDA account set on the server. You can also add your own here." : "No account yet. Add a demo account from your broker so the bot can place real demo orders for you."}
            </p>
          )}
          {d.accounts.map((a) => (
            <div key={a.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-line p-3 text-sm">
              <Dot on={!a.check_error} />
              <div className="min-w-0 flex-1">
                <p className="font-medium">{a.label || `${a.title} account`} <span className="num text-muted">{a.account_id}</span></p>
                <p className="text-xs text-muted">{a.title} {a.environment === "practice" ? "demo" : "real money"}{a.detail ? ` · ${a.detail}` : ""} · {a.currency ?? "?"}{a.token_hint ? ` · key ${a.token_hint}` : ""}</p>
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
              <p className="text-sm font-medium">Add a broker account</p>
              <div className="flex flex-wrap gap-2 text-sm">
                {kinds.map((k) => (
                  <button key={k} type="button" onClick={() => setKind(k)} aria-pressed={kind === k}
                    className={`rounded-lg border px-3 py-1.5 ${kind === k ? "border-accent bg-accent/15" : "border-line"}`}>
                    {KIND_NAMES[k]}
                  </button>
                ))}
              </div>
              {d.live_available && kind !== "ctrader" && (
                <div className="flex gap-2 text-sm">
                  {(["practice", "live"] as const).map((e) => (
                    <button key={e} type="button" onClick={() => setEnv(e)} aria-pressed={env === e}
                      className={`rounded-lg border px-3 py-1.5 ${env === e ? (e === "live" ? "border-warn bg-warn/15" : "border-accent bg-accent/15") : "border-line"}`}>
                      {e === "practice" ? "Demo" : "Real money"}
                    </button>
                  ))}
                </div>
              )}
              {kind === "oanda" && (<>
                <p className="text-xs text-muted">
                  In OANDA, open your {env === "live" ? "real (live)" : "practice"} account, then My Account, Manage API Access, and create a token. Your account number looks like {env === "live" ? "001-001-1234567-001" : "101-004-1234567-001"}.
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
              </>)}
              {kind === "capital" && (<>
                <p className="text-xs text-muted">
                  In Capital.com, open Settings, then API integrations, and generate an API key. You choose a separate password for the key there. Forex, gold and silver can all be traded through it.{env === "live" ? " Use the key from your real account." : " The same key works for your demo account."}
                </p>
                <label className="block text-xs text-muted">Capital.com sign-in email
                  <input className={`${input} mt-1`} required type="email" value={cap.identifier} onChange={(e) => setCap({ ...cap, identifier: e.target.value.trim() })} autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">API key
                  <input className={`${input} mt-1`} required type="password" value={cap.api_key} onChange={(e) => setCap({ ...cap, api_key: e.target.value.trim() })} autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">API key password (the one you set for this key)
                  <input className={`${input} mt-1`} required type="password" value={cap.password} onChange={(e) => setCap({ ...cap, password: e.target.value })} autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">Account ID (optional, leave empty for your main account)
                  <input className={`${input} mt-1`} inputMode="numeric" value={cap.account_id} onChange={(e) => setCap({ ...cap, account_id: e.target.value.trim() })} autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">Name (optional)
                  <input className={`${input} mt-1`} maxLength={80} value={cap.label} onChange={(e) => setCap({ ...cap, label: e.target.value })} placeholder="My Capital.com demo" />
                </label>
                <p className="text-xs text-muted">Checked with Capital.com, then stored encrypted, because Capital.com asks the app to sign in again every 10 minutes. Never shown again. Use this account only for the bot: trades made by hand there stop new bot trades until you check them.</p>
              </>)}
              {kind === "exness" && (<>
                <p className="text-xs text-muted">
                  Uses the official Exness Trader API. In your Exness Personal Area open Key Management and create an API key with trading read and write access. Only fully verified &quot;Exness trading accounts&quot; can do this; a standard MetaTrader account can&apos;t (use MetaTrader 4/5 for that). Exness gives you a key id and a private key: paste both here, never in chat.
                </p>
                <label className="block text-xs text-muted">Exness trading account number
                  <input className={`${input} mt-1`} required inputMode="numeric" value={ex.account_id} onChange={(e) => setEx({ ...ex, account_id: e.target.value.trim() })} placeholder="12345678" autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">API key id
                  <input className={`${input} mt-1`} required value={ex.api_key} onChange={(e) => setEx({ ...ex, api_key: e.target.value.trim() })} placeholder="exnsk-..." autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">Private key (128-character key or the PEM text)
                  <textarea className={`${input} mt-1 h-20 font-mono text-xs`} required value={ex.private_key} onChange={(e) => setEx({ ...ex, private_key: e.target.value })} autoComplete="off" spellCheck={false} />
                </label>
                <label className="block text-xs text-muted">Gateway address (from Key Management; leave as is if unsure)
                  <input className={`${input} mt-1`} required value={ex.gateway} onChange={(e) => setEx({ ...ex, gateway: e.target.value.trim() })} autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">Name (optional)
                  <input className={`${input} mt-1`} maxLength={80} value={ex.label} onChange={(e) => setEx({ ...ex, label: e.target.value })} placeholder="My Exness demo" />
                </label>
                <p className="text-xs text-muted">Checked with Exness, then stored encrypted and never shown again. Exness doesn&apos;t say through its API whether an account is demo or real, so choose correctly above. New connection: not yet tested with a real Exness account, so start with a demo account and tiny risk.</p>
              </>)}
              {kind === "metaapi" && (<>
                <p className="text-xs text-muted">
                  Works with most brokers that use MetaTrader 4 or 5. Use the login, password and server name your broker gave you for this {env === "live" ? "real" : "demo"} account (the server name is shown in MetaTrader when you log in).
                </p>
                <div className="flex gap-2 text-sm">
                  {(["mt5", "mt4"] as const).map((pf) => (
                    <button key={pf} type="button" onClick={() => setMt({ ...mt, platform: pf })} aria-pressed={mt.platform === pf}
                      className={`rounded-lg border px-3 py-1.5 ${mt.platform === pf ? "border-accent bg-accent/15" : "border-line"}`}>
                      {pf.toUpperCase()}
                    </button>
                  ))}
                </div>
                <label className="block text-xs text-muted">Login (account number)
                  <input className={`${input} mt-1`} required inputMode="numeric" value={mt.login} onChange={(e) => setMt({ ...mt, login: e.target.value.trim() })} placeholder="51234567" autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">Trading password (not the investor password)
                  <input className={`${input} mt-1`} required type="password" value={mt.password} onChange={(e) => setMt({ ...mt, password: e.target.value })} autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">Server
                  <input className={`${input} mt-1`} required value={mt.server} onChange={(e) => setMt({ ...mt, server: e.target.value.trim() })} placeholder="ICMarketsSC-Demo" autoComplete="off" />
                </label>
                <label className="block text-xs text-muted">Name (optional)
                  <input className={`${input} mt-1`} maxLength={80} value={mt.label} onChange={(e) => setMt({ ...mt, label: e.target.value })} placeholder="My MT5 demo" />
                </label>
                <p className="text-xs text-muted">The password goes only to MetaApi, the service that connects this app to MetaTrader. This app does not store it.</p>
              </>)}
              {kind === "ctrader" && (
                <p className="text-xs text-muted">
                  You will go to cTrader to sign in with your cTrader ID and tick the accounts to give access to. Demo and real accounts both show there{d.live_available ? "" : "; real ones are skipped while real money is switched off"}. Then you come back here.
                </p>
              )}
              <div className="flex gap-2">
                <Button type="submit" disabled={busy}>{busy ? "Working..." : kind === "ctrader" ? "Connect cTrader" : "Connect"}</Button>
                <Button type="button" variant="ghost" onClick={() => setOpen(false)} disabled={busy}>Cancel</Button>
              </div>
              {hidden.length > 0 && (
                <p className="text-xs text-muted">{hidden.map((k) => KIND_NAMES[k]).join(" and ")} {hidden.length > 1 ? "are" : "is"} built in but not switched on for this platform yet. Ask the owner if you need {hidden.length > 1 ? "them" : "it"}.</p>
              )}
            </form>
          )}
          {!d.live_available ? <p className="text-xs text-muted">Real-money accounts are not switched on yet.</p> : (
            <div className="space-y-2 rounded-xl border border-warn/30 bg-warn/5 p-3 text-sm">
              <p className="font-medium">Real money: {d.live_unlocked ? <span className="text-warn">on</span> : "off"}</p>
              {d.live_unlocked && d.live_problem && <p className="text-xs text-warn">{d.live_problem}</p>}
              {d.live_unlocked && <p className="text-xs text-muted">For real money, risk per trade must be 0.25% or less and the daily loss limit 1% or less. If anything looks wrong at the broker, the emergency stop switches on by itself.</p>}
              {d.live_unlocked ? (
                <>
                  <Button variant="ghost" onClick={turnOff} disabled={busy}>Turn real money off</Button>
                  <RealUnproven />
                </>
              ) : !unlock.open ? (
                <button onClick={() => setUnlock({ ...unlock, open: true })} className="text-xs text-warn underline">Turn real money on</button>
              ) : (
                <form onSubmit={turnOn} className="space-y-2">
                  <p className="text-xs text-ink/80">
                    With real money, the bot places real trades with your money at your broker. You can lose money, sometimes more than one trade&apos;s planned risk when prices jump. Past results do not promise future results. You stay responsible for every trade made on your account. The same risk limits and the emergency stop still apply.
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
