"use client";
import { useState } from "react";
import { Badge, Button, Card } from "@/components/ui";
import { api, ApiError, decimals, SignalList, SignalRow } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const usd = (x: number | null | undefined) => (x === null || x === undefined ? "–" : `${x < 0 ? "-" : ""}$${Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);

const STATE: Record<SignalRow["state"], { text: string; tone: "up" | "warn" | "muted" }> = {
  fresh: { text: "Place now", tone: "up" },
  moved: { text: "Price moved: skip", tone: "warn" },
  running: { text: "Too late to enter", tone: "muted" },
  closed: { text: "Ended", tone: "muted" },
};

/** Signals only: what to place by hand, the size for the user's own balance, and a way to note what they did. */
export function SignalsCard({ onBalance }: { onBalance?: () => void }) {
  const sig = usePolling(() => api<SignalList>("/api/signals?limit=20"), 15000, "", "signals-20");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const d = sig.data;
  if (!d || (!d.on && d.items.length === 0)) return null;

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await fn(); } catch (e) { setErr(e instanceof ApiError ? e.message : "Request failed"); } finally { setBusy(false); sig.refresh(); onBalance?.(); }
  };
  const mark = (s: SignalRow, action: "took" | "skipped" | "clear") =>
    run(() => api(`/api/signals/${s.id}/action`, { method: "POST", body: JSON.stringify({ action }) }));
  const editBalance = () => {
    const t = window.prompt("Your trading account's balance in USD. Signal sizes and loss limits use it.", d.balance ? String(d.balance) : "");
    if (t === null) return;
    const n = Number(t.replace(/[$,\s]/g, ""));
    if (!(n > 0)) { setErr("Type a number above 0."); return; }
    run(() => api("/api/signals/balance", { method: "PUT", body: JSON.stringify({ balance: n }) }));
  };

  return (
    <Card title="Signals" right={<button onClick={editBalance} disabled={busy} className="text-xs text-accent-2 underline">Balance {d.balance ? usd(d.balance) : "not set"}</button>}>
      <p className="mb-3 text-sm text-muted">
        {d.on ? "Signals only: the bot sends nothing to a broker. Place each signal yourself at your broker with the same stop loss and take profit. " : "Signals mode is off. These are your past signals. "}
        Sizes fit your balance. Results below assume you took every signal, so tap what you did to keep your own record.
      </p>
      {err && <p className="mb-2 text-sm text-down">{err}</p>}
      {d.items.length === 0 ? <p className="text-sm text-muted">No signals yet. One appears when a strategy that passed the Lab finds a trade and the risk checks approve it. You get an alert too.</p> : (
        <ul className="space-y-2">
          {d.items.map((s) => {
            const dp = decimals(s.instrument);
            const st = STATE[s.state];
            return (
              <li key={s.id} className="rounded-xl border border-line bg-panel-2 p-3 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`font-semibold ${s.direction === 1 ? "text-up" : "text-down"}`}>{s.side} {s.pair}</span>
                  <span className="num">{s.lots.toFixed(2)} lots</span>
                  <Badge tone={st.tone}>{st.text}</Badge>
                  {s.action && <Badge tone="accent">{s.action === "took" ? "You took it" : "You skipped it"}</Badge>}
                  <span className="ml-auto text-xs text-muted">{new Date(s.opened_at).toLocaleString()}</span>
                </div>
                <div className="num mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-4">
                  <span>Entry about <b>{s.entry_price.toFixed(dp)}</b></span>
                  <span>Stop loss <b className="text-down">{s.stop.toFixed(dp)}</b>{s.stop_moved && <span className="text-accent-2"> (moved)</span>}</span>
                  <span>Take profit <b className="text-up">{s.target?.toFixed(dp) ?? "none"}</b></span>
                  <span>Risk about <b>{usd(s.risk_usd)}</b></span>
                </div>
                {s.state === "fresh" || s.state === "moved"
                  ? <p className="mt-1 text-xs text-muted">Place it before {new Date(s.valid_until).toLocaleTimeString()}, and skip it if price is past {s.dont_enter_beyond.toFixed(dp)}{s.price_now !== null && <> (now {s.price_now.toFixed(dp)})</>}.</p>
                  : s.status === "closed"
                    ? <p className="mt-1 text-xs">Ended: <span className={(s.pnl_usd ?? 0) >= 0 ? "text-up" : "text-down"}>{usd(s.pnl_usd)}</span> <span className="text-muted">({s.exit_reason})</span></p>
                    : <p className="mt-1 text-xs text-muted">Still being followed{s.unrealised_usd !== undefined && s.unrealised_usd !== null && <>: <span className={s.unrealised_usd >= 0 ? "text-up" : "text-down"}>{usd(s.unrealised_usd)}</span> so far</>}.</p>}
                {s.reason && <p className="mt-1 text-xs text-muted">{s.reason}</p>}
                <div className="mt-2 flex gap-2">
                  {s.action ? <button disabled={busy} onClick={() => mark(s, "clear")} className="text-xs text-muted underline">Undo</button> : <>
                    <Button variant="ghost" className="!px-3 !py-1.5 text-xs" disabled={busy} onClick={() => mark(s, "took")}>I took it</Button>
                    <Button variant="ghost" className="!px-3 !py-1.5 text-xs" disabled={busy} onClick={() => mark(s, "skipped")}>Skipped</Button>
                  </>}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
