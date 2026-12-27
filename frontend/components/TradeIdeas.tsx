"use client";
import { useEffect, useRef, useState } from "react";
import { CONTROLS_EVENT } from "@/components/Controls";
import { Badge, Button, Card } from "@/components/ui";
import { api, ApiError, TradeIdea, TradeIdeaList } from "@/lib/api";
import { PlanView } from "@/components/TradePlan";
import { usePolling } from "@/lib/usePolling";

const usd = (x: number) => `$${x.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

const STATUS: Record<TradeIdea["status"], { text: string; tone: "up" | "down" | "warn" | "muted" | "accent" }> = {
  pending: { text: "Waiting for you", tone: "accent" },
  approved: { text: "Approved", tone: "up" },
  rejected: { text: "Rejected", tone: "muted" },
  expired: { text: "Expired", tone: "muted" },
  failed: { text: "Not placed", tone: "warn" },
};

const LOOK_EVERY = 5 * 60_000;

export function useTradeIdeas() {
  return usePolling(() => api<TradeIdeaList>("/api/trade-ideas?limit=10"), 15000, "", "trade-ideas");
}

/** One trade the bot found. Nothing is placed until the user taps Approve; every check runs again at that moment. */
export function IdeaBox({ idea, onDone }: { idea: TradeIdea; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const pending = idea.status === "pending";
  const where = idea.signals ? "Signal for you to place" : idea.real_money ? "REAL MONEY" : idea.broker === "paper" ? "Paper (pretend money)" : "Demo account";
  const decide = async (what: "approve" | "reject") => {
    let confirmReal = false;
    if (what === "approve" && idea.real_money) {
      if (!window.confirm(`Place this REAL-MONEY trade? ${idea.side} ${idea.pair}, ${idea.lots.toFixed(2)} lots. You could lose about ${usd(idea.risk_usd)} if the stop is hit.`)) return;
      confirmReal = true;
    }
    setBusy(true); setErr(null);
    try {
      await api(`/api/trade-ideas/${idea.id}/${what}`, { method: "POST", body: JSON.stringify(what === "approve" ? { confirm_real: confirmReal } : {}) });
      window.dispatchEvent(new Event(CONTROLS_EVENT));
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Request failed");
    } finally {
      setBusy(false); onDone();
    }
  };
  const st = STATUS[idea.status];
  return (
    <div className={`rounded-xl border p-3 text-sm ${pending ? (idea.real_money ? "border-warn bg-warn/5" : "border-accent bg-accent/5") : "border-line bg-panel-2"}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className={`font-semibold ${idea.direction === 1 ? "text-up" : "text-down"}`}>{idea.side} {idea.pair}</span>
        <span className="num">{idea.lots.toFixed(2)} lots</span>
        <Badge tone={idea.real_money ? "warn" : "muted"}>{where}</Badge>
        <Badge tone={st.tone}>{st.text}</Badge>
      </div>
      <div className="num mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
        <span>Entry about <b>{idea.entry}</b>{idea.price_now !== null && pending && <span className="text-muted"> (now {idea.price_now})</span>}</span>
        <span>Stop loss <b className="text-down">{idea.stop}</b></span>
        <span>Take profit <b className="text-up">{idea.target ?? "none"}</b></span>
        <span>Money at risk <b>{usd(idea.risk_usd)}</b>{idea.risk_pct != null && <span className="text-muted"> ({idea.risk_pct}% of account)</span>}</span>
        <span>Size <b>{idea.lots.toFixed(2)} lots</b></span>
        <span>Strategy <b>{idea.plan?.strategy_name ?? idea.strategy}</b>{idea.limit_entry && <span className="text-muted"> (limit order)</span>}</span>
      </div>
      {idea.reason && <p className="mt-1 text-xs text-muted">{idea.reason}</p>}
      {idea.plan ? <PlanView plan={idea.plan} compact={!pending} /> : idea.odds && <p className="mt-1 text-xs text-muted">{idea.odds}</p>}
      {pending ? (
        <>
          <div className="mt-2 flex items-center gap-2">
            <Button className="!px-4 !py-1.5 text-xs" disabled={busy} onClick={() => decide("approve")}>Approve</Button>
            <Button variant="ghost" className="!px-4 !py-1.5 text-xs" disabled={busy} onClick={() => decide("reject")}>Reject</Button>
            <span className="text-[11px] text-muted">Open until {new Date(idea.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}. Every check runs again when you approve.</span>
          </div>
        </>
      ) : idea.note && <p className="mt-1 text-xs text-muted">{idea.note}</p>}
      {err && <p className="mt-1 text-xs text-down">{err}</p>}
    </div>
  );
}

/** Trading page: trades waiting for Approve or Reject, and the "Ask me first" switch. */
export function TradeIdeasCard() {
  const q = useTradeIdeas();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const d = q.data;
  // While you are on this page and looking for trades, Forex AI looks again every 5 minutes. Nothing runs when the
  // page is closed or hidden, and every trade it finds still waits for your Approve.
  const looking = !!d?.trading_on && !d?.automatic;
  const busyRef = useRef(false);
  const refresh = q.refresh;
  useEffect(() => {
    if (!looking) return;
    const t = setInterval(async () => {
      if (document.hidden || busyRef.current) return;
      busyRef.current = true;
      try {
        const r = await api<{ ideas?: TradeIdea[] }>("/api/trade-ideas/find", { method: "POST" }, 120000);
        if (r.ideas?.length) setMsg(`Found ${r.ideas.length}. Approve or reject below.`);
      } catch { /* the next look tries again */ } finally {
        busyRef.current = false;
        refresh();
      }
    }, LOOK_EVERY);
    return () => clearInterval(t);
  }, [looking, refresh]);
  if (!d) return null;
  const pending = d.items.filter((i) => i.status === "pending");
  const recent = d.items.filter((i) => i.status !== "pending").slice(0, 3);
  const find = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ ok: boolean; why?: string; ideas: TradeIdea[]; checked: { pair: string; strategy: string; result: string }[];
        verdict?: "TRADE" | "NO TRADE"; no_trade_text?: string | null }>("/api/trade-ideas/find", { method: "POST" }, 120000);
      setMsg(r.ideas?.length ? `Found ${r.ideas.length}. Approve or reject below.`
        : (r.no_trade_text ?? r.why ?? "NO TRADE right now.") + (r.ok ? "\nI'll keep looking every 5 minutes while this page is open." : ""));
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : "Request failed");
    } finally { setBusy(false); q.refresh(); }
  };
  const stop = async () => {
    setBusy(true);
    try { await api("/api/trade-ideas/stop", { method: "POST" }); } finally { setBusy(false); q.refresh(); setMsg("Stopped looking. Paper trading (if on) still asks before every trade."); }
  };
  return (
    <Card title="Trades to approve" right={d.trading_on
      ? <Button variant="ghost" className="!px-3 !py-1.5 text-xs" disabled={busy} onClick={find}>Look again now</Button>
      : <Button className="!px-3 !py-1.5 text-xs" disabled={busy} onClick={find}>Find a trade now</Button>}>
      {d.automatic_locked && !d.automatic
        ? <p className="mb-3 rounded-xl border border-up/40 bg-up/5 p-3 text-sm"><b>You approve your own trades.</b> Every trade the bot finds for your account waits here for your Approve or Reject. Nothing is placed without your tap, and nobody else can approve for you.</p>
        : <ApprovalSwitch automatic={d.automatic} onChange={q.refresh} />}
      <p className="mb-3 text-sm text-muted">
        {d.trading_on
          ? (d.automatic
            ? "The bot is looking for trades and placing them by itself (you switched automatic trading on). Every risk check still applies."
            : "The bot is looking for trades while this page is open (every 5 minutes). Each one waits here for your Approve or Reject. Nothing is placed without your tap.")
          : "Tap Find a trade now, or tell the Tutor \"I want to trade today\". Each trade the bot finds waits here for your Approve or Reject."}
      </p>
      {d.trading_on && !d.automatic && (
        <button onClick={stop} disabled={busy} className="mb-3 block text-xs text-muted underline">Stop looking for trades (paper mode keeps looking until you stop paper trading)</button>)}
      {msg && <p className="mb-3 whitespace-pre-line text-sm">{msg}</p>}
      <div className="space-y-2">
        {pending.map((i) => <IdeaBox key={i.id} idea={i} onDone={q.refresh} />)}
        {recent.map((i) => <IdeaBox key={i.id} idea={i} onDone={q.refresh} />)}
      </div>
    </Card>
  );
}

const AUTO_SENTENCE = "I want automatic trades";

/** Manual approval is on 24/7 by default. Only the owner can switch automatic trading on, by typing the sentence. */
function ApprovalSwitch({ automatic, onChange }: { automatic: boolean; onChange: () => void }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = async (on: boolean) => {
    setBusy(true); setErr(null);
    try {
      await api("/api/trading/automatic", { method: "POST", body: JSON.stringify({ on, confirm: on ? text : "" }) });
      setOpen(false); setText(""); onChange();
    } catch (e) { setErr(e instanceof ApiError ? e.message : "Request failed"); } finally { setBusy(false); }
  };
  if (automatic) return (
    <div className="mb-3 rounded-xl border border-warn bg-warn/5 p-3 text-sm">
      <p><b>Automatic trading is ON.</b> Trades go out without your tap (risk checks still apply).</p>
      <Button className="mt-2 !px-3 !py-1.5 text-xs" disabled={busy} onClick={() => set(false)}>Turn off: ask me before every trade</Button>
      {err && <p className="mt-1 text-xs text-down">{err}</p>}
    </div>);
  return (
    <div className="mb-3 rounded-xl border border-up/40 bg-up/5 p-3 text-sm">
      <p><b>Manual approval is on, 24/7.</b> Every trade, paper included, waits for your Approve. No timer, strategy or schedule changes this.</p>
      {!open
        ? <button className="mt-1 text-xs text-muted underline" onClick={() => setOpen(true)}>Switch automatic trading on…</button>
        : <div className="mt-2 space-y-2">
            <p className="text-xs">To let the bot place trades without asking, type: <b>{AUTO_SENTENCE}</b></p>
            <input className="w-full rounded-lg border border-line bg-panel-2 px-2 py-1.5 text-sm" value={text} onChange={(e) => setText(e.target.value)} placeholder={AUTO_SENTENCE} />
            <div className="flex gap-2">
              <Button variant="ghost" className="!px-3 !py-1.5 text-xs" disabled={busy} onClick={() => { setOpen(false); setText(""); }}>Cancel</Button>
              <Button className="!px-3 !py-1.5 text-xs" disabled={busy || text.trim() !== AUTO_SENTENCE} onClick={() => set(true)}>Switch on</Button>
            </div>
          </div>}
      {err && <p className="mt-1 text-xs text-down">{err}</p>}
    </div>);
}
