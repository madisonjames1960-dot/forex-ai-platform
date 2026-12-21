"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { CONTROLS_EVENT } from "@/components/Controls";
import { IdeaBox, useTradeIdeas } from "@/components/TradeIdeas";
import { Badge, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError, ChatMsg, TradeIdea } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const QUICK = [
  "What is happening in the forex market today?",
  "Why did my last trade lose?",
  "Is my strategy actually working?",
  "Why is the system not trading?",
  "What does leverage mean?",
  "What is a pip?",
  "Why can a strategy win 70% of trades and still lose money?",
  "What does my risk setting mean in dollars?",
];
const COMMANDS: [string, string, string?][] = [
  ["I want to trade today", "Find me a trade"],
  ["/status", "Status"], ["/account", "Account"], ["/positions", "Positions"],
  ["/pause", "Pause new trades", "Pause new trades? Open positions keep their stops and targets."],
  ["/briefing", "Today's briefing"],
  ["/stop", "Emergency stop", "Switch on the emergency stop? Every open trade will be closed at the current price, and no new trades will open until you release it."],
];

function Bubble({ m, ideas, onIdea }: { m: ChatMsg; ideas: Record<number, TradeIdea>; onIdea: () => void }) {
  const mine = m.role === "user";
  const ideaIds = m.actions.filter((a) => a.startsWith("idea:")).map((a) => Number(a.slice(5)));
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div className={`max-w-[88%] rounded-2xl px-4 py-3 text-sm ${mine ? "bg-accent text-white" : "border border-line bg-panel"}`}>
        <p className="whitespace-pre-wrap leading-relaxed">{m.content}</p>
        {!mine && (m.tools_used.length > 0 || m.actions.length > 0 || m.source === "command") && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {m.source === "command" && <Badge>command</Badge>}
            {m.actions.filter((a) => !a.startsWith("link:") && !a.startsWith("idea:")).map((a) => <Badge key={a} tone="warn">{a}</Badge>)}
            {m.actions.filter((a) => a.startsWith("link:/settings")).map((a) => {
              const [href, label] = a.slice(5).split("|");
              return <Link key={a} href={href} className="rounded-lg border border-accent bg-accent/15 px-2.5 py-1 text-xs text-ink">{label || "Open Settings"}</Link>;
            })}
            {m.tools_used.length > 0 && <span className="text-[11px] text-muted">Data used: {m.tools_used.map((t) => t.replace(/^get_/, "").replace(/_/g, " ")).join(", ")}</span>}
          </div>
        )}
        {ideaIds.length > 0 && (
          <div className="mt-3 space-y-2">
            {ideaIds.map((id) => ideas[id] ? <IdeaBox key={id} idea={ideas[id]} onDone={onIdea} /> : null)}
          </div>
        )}
        <p className={`mt-1 text-[10px] ${mine ? "text-white/70" : "text-muted"}`}>{new Date(m.time).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</p>
      </div>
    </div>
  );
}

export default function AssistantPage() {
  const chat = usePolling(() => api<{ messages: ChatMsg[]; ai_configured: boolean; help: string }>("/api/chat"), 3600000);
  const [msgs, setMsgs] = useState<ChatMsg[] | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const tempId = useRef(-1);  // temporary ids for messages not yet saved
  const shown = msgs ?? chat.data?.messages ?? null;
  const ideaList = useTradeIdeas();
  const ideas = Object.fromEntries((ideaList.data?.items ?? []).map((i) => [i.id, i]));

  useEffect(() => {
    // "Ask the tutor about this" links open this page with the question ready to send (?q=...).
    const q = new URLSearchParams(window.location.search).get("q");
    if (q) queueMicrotask(() => setText(q.slice(0, 4000)));
  }, []);

  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth" });
  }, [shown?.length, busy]);

  const send = async (t: string, confirmText?: string) => {
    const body = t.trim();
    if (!body || busy) return;
    if (confirmText && !window.confirm(confirmText)) return;
    setBusy(true);
    setErr(null);
    setText("");
    tempId.current -= 1;
    const optimistic: ChatMsg = { id: tempId.current, role: "user", content: body, tools_used: [], actions: [], source: "ai", time: new Date().toISOString() };
    setMsgs([...(shown ?? []), optimistic]);
    try {
      const r = await api<{ reply: ChatMsg }>("/api/chat", { method: "POST", body: JSON.stringify({ text: body }) }, 120000);
      setMsgs((cur) => [...(cur ?? []), r.reply]);
      if (r.reply.actions.length) window.dispatchEvent(new Event(CONTROLS_EVENT));
      if (r.reply.actions.some((a) => a.startsWith("idea:"))) ideaList.refresh();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Message failed");
    } finally {
      setBusy(false);
    }
  };

  const clear = async () => {
    if (!window.confirm("Clear the whole chat history?")) return;
    await api("/api/chat", { method: "DELETE" });
    setMsgs([]);
  };

  return (
    <div className="flex h-[calc(100dvh-10rem)] flex-col lg:h-[calc(100dvh-3rem)]">
      <div className="mb-3 flex items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Tutor</h1>
          <p className="text-sm text-muted">Ask anything about forex, the market today, your trades or your strategies. No question is too basic. Answers about your account come from the platform&apos;s real data.</p>
        </div>
        {shown && shown.length > 0 && <button onClick={clear} className="shrink-0 text-xs text-muted underline hover:text-ink">Clear chat</button>}
      </div>

      {chat.data && !chat.data.ai_configured && (
        <p className="mb-3 rounded-xl border border-warn/30 bg-warn/10 p-3 text-sm text-warn">
          AI is not connected, so only the command buttons work. Add a free Gemini key as <code className="text-ink">GEMINI_API_KEY</code> on the server (see <Link href="/settings" className="underline">Settings</Link>).
        </p>
      )}

      <div className="mb-3 flex gap-2 overflow-x-auto pb-1">
        {COMMANDS.map(([cmd, label, confirm]) => (
          <button key={cmd} disabled={busy} onClick={() => send(cmd, confirm)}
            className={`shrink-0 rounded-lg border px-3 py-1.5 text-xs ${cmd === "/stop" ? "border-down/50 text-down hover:bg-down/10" : "border-line text-ink/90 hover:bg-white/5"}`}>{label}</button>
        ))}
      </div>

      <div className="flex-1 space-y-3 overflow-y-auto rounded-2xl border border-line bg-bg/60 p-3 sm:p-4">
        {chat.error && <ErrorNote error={chat.error} />}
        {!shown && !chat.error && <Skeleton className="h-40" />}
        {shown && shown.length === 0 && (
          <div className="py-6">
            <p className="mb-3 text-center text-sm text-muted">Try one of these:</p>
            <div className="flex flex-wrap justify-center gap-2">
              {QUICK.map((q) => <button key={q} disabled={busy || !chat.data?.ai_configured} onClick={() => send(q)}
                className="rounded-xl border border-accent/30 bg-accent/10 px-3 py-2 text-left text-sm text-ink/90 hover:bg-accent/20 disabled:opacity-40">{q}</button>)}
            </div>
            <p className="mt-4 text-center text-xs text-muted">{chat.data?.help}</p>
          </div>
        )}
        {shown?.map((m) => <Bubble key={m.id} m={m} ideas={ideas} onIdea={ideaList.refresh} />)}
        {busy && <div className="flex justify-start"><div className="rounded-2xl border border-line bg-panel px-4 py-3 text-sm text-muted">Checking your data...</div></div>}
        <div ref={end} />
      </div>

      {shown && shown.length > 0 && (
        <div className="mt-2 flex gap-2 overflow-x-auto pb-1">
          {QUICK.slice(0, 4).map((q) => <button key={q} disabled={busy || !chat.data?.ai_configured} onClick={() => send(q)}
            className="shrink-0 rounded-lg border border-line px-3 py-1 text-xs text-muted hover:text-ink disabled:opacity-40">{q}</button>)}
        </div>
      )}
      {err && <p className="mt-2 text-sm text-down">{err}</p>}
      <form onSubmit={(e) => { e.preventDefault(); send(text); }} className="mt-2 flex gap-2">
        <input value={text} onChange={(e) => setText(e.target.value)} disabled={busy} maxLength={4000}
          placeholder={chat.data?.ai_configured ? "Ask anything, e.g. what is a pip? Or type /help" : "Type a command, e.g. /explain leverage"}
          className="flex-1 rounded-xl border border-line bg-panel px-4 py-3 text-sm outline-none focus:border-accent" aria-label="Message" />
        <button type="submit" disabled={busy || !text.trim()} className="rounded-xl bg-accent px-5 text-sm font-medium text-white hover:bg-accent-2 disabled:opacity-50">Send</button>
      </form>
      <p className="mt-1.5 text-[11px] text-muted">The assistant can pause new trades or switch on the emergency stop when you ask. The emergency stop also closes open trades. When you say you want to trade, it finds trades for you to Approve or Reject: only your tap places one. It cannot change risk limits or turn trading on.</p>
    </div>
  );
}
