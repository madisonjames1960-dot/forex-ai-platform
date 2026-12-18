"use client";
import { useState } from "react";
import { Badge, Button, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError, CustomMethod, Recipe } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const VIDEO_WAIT_MS = 125000; // the server stops the AI after about 110 seconds (the website's 120-second forwarding limit)
const SESSIONS = [["asia", "Asia"], ["london", "London"], ["new_york", "New York"]] as const;
const COPY: Record<string, { tone: "up" | "warn" | "down"; label: string }> = {
  yes: { tone: "up", label: "Can copy" }, partly: { tone: "warn", label: "Can copy part of it" }, no: { tone: "down", label: "Can't copy" },
};

const input = "mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2 text-sm outline-none focus:border-accent";

function errText(e: unknown) {
  return e instanceof ApiError ? e.message : "Request failed";
}

function List({ title, items, tone = "text-ink/90" }: { title: string; items?: string[]; tone?: string }) {
  if (!items || items.length === 0) return null;
  return (
    <div>
      <p className="text-xs text-muted">{title}</p>
      <ul className={`mt-0.5 list-disc space-y-0.5 pl-5 text-sm ${tone}`}>{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
    </div>
  );
}

function Editor({ m, onSaved, onCancel }: { m: CustomMethod; onSaved: () => void; onCancel: () => void }) {
  const start: Recipe = m.rules ?? { long: [], short: [], stop: { kind: "atr", mult: 1.5 }, target: { rr: 2 }, max_bars: null, sessions: [] };
  const [name, setName] = useState(m.name);
  const [r, setR] = useState<Recipe>(start);
  const [json, setJson] = useState(JSON.stringify(start, null, 2));
  const [advanced, setAdvanced] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // plain-English wording of each rule, removed together with the rule so they stay in step
  const [labels, setLabels] = useState({ long: m.plain?.buy ?? [], short: m.plain?.sell ?? [] });
  const remove = (side: "long" | "short", i: number) => {
    setR({ ...r, [side]: r[side].filter((_, j) => j !== i) });
    setLabels({ ...labels, [side]: labels[side].filter((_, j) => j !== i) });
  };

  const stopVal = r.stop.kind === "atr" ? r.stop.mult : r.stop.kind === "pips" ? r.stop.pips : r.stop.width;
  const setStop = (kind: Recipe["stop"]["kind"], v: number) =>
    setR({ ...r, stop: kind === "atr" ? { kind, mult: v } : kind === "pips" ? { kind, pips: v } : { kind, width: Math.round(v), buffer_atr: r.stop.buffer_atr ?? 0.1 } });
  const flipSession = (s: Recipe["sessions"][number]) =>
    setR({ ...r, sessions: r.sessions.includes(s) ? r.sessions.filter((x) => x !== s) : [...r.sessions, s] });

  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      const rules = advanced ? JSON.parse(json) : r;
      await api(`/api/lab/custom/${m.id}`, { method: "PUT", body: JSON.stringify({ name, rules }) });
      onSaved();
    } catch (e) {
      setErr(e instanceof SyntaxError ? "The advanced rules are not valid JSON." : errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 space-y-3 rounded-xl border border-line p-3">
      <label className="block text-sm"><span className="text-ink/90">Name</span>
        <input value={name} maxLength={80} onChange={(e) => setName(e.target.value)} className={input} /></label>
      {!advanced && (
        <>
          {(["long", "short"] as const).map((side) => r[side].length > 0 && (
            <div key={side}>
              <p className="text-xs text-muted">{side === "long" ? "Buy when all of these are true" : "Sell when all of these are true"}</p>
              <ul className="mt-1 space-y-1">
                {r[side].map((_, i) => (
                  <li key={i} className="flex items-center gap-2 text-sm">
                    <span className="flex-1">{labels[side][i] ?? "Rule " + (i + 1)}</span>
                    <button type="button" onClick={() => remove(side, i)}
                      className="rounded-lg border border-line px-2 py-0.5 text-xs text-muted hover:text-down">Remove</button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <label className="block text-sm"><span className="text-ink/90">Stop type</span>
              <select value={r.stop.kind} onChange={(e) => setStop(e.target.value as Recipe["stop"]["kind"], e.target.value === "atr" ? 1.5 : e.target.value === "pips" ? 20 : 3)} className={input}>
                <option value="atr">ATR multiple</option><option value="swing">Last swing point</option><option value="pips">Fixed pips</option>
              </select></label>
            <label className="block text-sm"><span className="text-ink/90">{r.stop.kind === "atr" ? "x ATR" : r.stop.kind === "pips" ? "Pips" : "Swing width"}</span>
              <input type="number" step={r.stop.kind === "atr" ? 0.1 : 1} value={stopVal ?? ""} onChange={(e) => setStop(r.stop.kind, Number(e.target.value))} className={`num ${input}`} /></label>
            <label className="block text-sm"><span className="text-ink/90">Target (x risk)</span>
              <input type="number" step={0.1} min={0.5} max={10} value={r.target.rr} onChange={(e) => setR({ ...r, target: { rr: Number(e.target.value) } })} className={`num ${input}`} /></label>
            <label className="block text-sm"><span className="text-ink/90">Close after (candles)</span>
              <input type="number" min={1} max={500} placeholder="No limit" value={r.max_bars ?? ""} onChange={(e) => setR({ ...r, max_bars: e.target.value ? Number(e.target.value) : null })} className={`num ${input}`} /></label>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted">Trade only in:</span>
            {SESSIONS.map(([k, label]) => (
              <button key={k} type="button" aria-pressed={r.sessions.includes(k)} onClick={() => flipSession(k)}
                className={`rounded-lg border px-3 py-1 text-xs ${r.sessions.includes(k) ? "border-accent bg-accent/15 text-accent-2" : "border-line text-muted"}`}>{label}</button>
            ))}
            <span className="text-xs text-muted">{r.sessions.length === 0 ? "(none picked = any time)" : ""}</span>
          </div>
        </>
      )}
      {advanced && (
        <label className="block text-sm"><span className="text-ink/90">Rules (advanced)</span>
          <textarea value={json} onChange={(e) => setJson(e.target.value)} rows={14} spellCheck={false} className={`num font-mono text-xs ${input}`} /></label>
      )}
      <button type="button" className="text-xs text-accent-2" onClick={() => { if (!advanced) setJson(JSON.stringify(r, null, 2)); setAdvanced(!advanced); }}>
        {advanced ? "Back to simple editing" : "Advanced: edit every rule as text"}
      </button>
      {m.status === "approved" && <p className="text-xs text-warn">Changing the rules sends this method back to draft and switches it off until you approve and test it again.</p>}
      {err && <p className="text-sm text-down">{err}</p>}
      <div className="flex gap-2">
        <Button disabled={busy} onClick={save}>{busy ? "Saving..." : "Save changes"}</Button>
        <Button variant="ghost" disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

function MethodCard({ m, onChange }: { m: CustomMethod; onChange: () => void }) {
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const copy = COPY[m.notes.can_copy ?? "partly"];

  const act = async (path: string, ok: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await api(`/api/lab/custom/${m.id}/${path}`, { method: "POST" });
      setMsg({ ok: true, text: ok });
      onChange();
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    } finally {
      setBusy(false);
      setConfirm(false);
    }
  };

  return (
    <div className="border-b border-line/60 py-3 last:border-0">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-medium">{m.name}</p>
        <Badge tone={m.status === "approved" ? "up" : "muted"}>{m.status === "approved" ? "Approved for testing" : "Draft"}</Badge>
        <Badge tone={copy.tone}>{copy.label}</Badge>
      </div>
      <p className="mt-0.5 text-xs text-muted">
        From <a href={m.source_url} target="_blank" rel="noopener noreferrer" className="text-accent-2 hover:underline">{m.video_title || "the video"}</a>
        {" · "}version {m.version}
      </p>
      {m.summary && <p className="mt-2 text-sm text-ink/90">{m.summary}</p>}
      {m.plain ? (
        <div className="mt-2 space-y-2">
          <List title="Buy when all of these are true" items={m.plain.buy} />
          <List title="Sell when all of these are true" items={m.plain.sell} />
          <p className="text-sm"><span className="text-muted">Stop: </span>{m.plain.stop}</p>
          <p className="text-sm"><span className="text-muted">Exit: </span>{m.plain.exit}</p>
          <p className="text-sm"><span className="text-muted">When: </span>{m.plain.sessions.join(", ")} · checked when each 1-hour candle closes</p>
        </div>
      ) : (
        <p className="mt-2 text-sm text-warn">{m.problem ?? "No rules could be written from this video, so it can't be tested."}</p>
      )}
      <div className="mt-2 space-y-2">
        <List title="What the app can't copy" items={m.notes.why_not} tone="text-down" />
        <List title="Not clear in the video (please check)" items={m.notes.unclear} tone="text-warn" />
        <List title="Choices the AI made to fill gaps" items={m.notes.assumptions} />
        {m.notes.pairs && m.notes.pairs.length > 0 && <p className="text-xs text-muted">Pairs the trader uses: {m.notes.pairs.map((p) => p.replace("_", "/")).join(", ")}</p>}
      </div>
      {msg && <p className={`mt-2 text-sm ${msg.ok ? "text-up" : "text-down"}`}>{msg.text}</p>}
      {editing ? (
        <Editor m={m} onCancel={() => setEditing(false)} onSaved={() => { setEditing(false); setMsg({ ok: true, text: "Saved." }); onChange(); }} />
      ) : (
        <div className="mt-3 flex flex-wrap gap-2">
          {m.status === "draft" && m.plain && (
            <Button disabled={busy} onClick={() => act("approve", "Approved. Pick it in \"2. Run a validation test\" to test it on real history.")}>Approve for testing</Button>
          )}
          <Button variant="ghost" disabled={busy} onClick={() => setEditing(true)}>Edit rules</Button>
          <Button variant="ghost" disabled={busy} onClick={() => (confirm ? act("discard", "Discarded.") : setConfirm(true))}
            className={confirm ? "text-down" : ""}>{confirm ? "Tap again to discard" : "Discard"}</Button>
        </div>
      )}
    </div>
  );
}

export function LearnFromVideo({ onStrategiesChanged }: { onStrategiesChanged: () => void }) {
  const methods = usePolling(() => api<{ items: CustomMethod[]; ai_connected: boolean }>("/api/lab/custom"), 600000, "", "lab-custom");
  const [url, setUrl] = useState("");
  const [part, setPart] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const refresh = () => { methods.refresh(); onStrategiesChanged(); };
  const learn = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const body: Record<string, unknown> = { url: url.trim() };
      if (part && from !== "") body.start_min = Number(from);
      if (part && to !== "") body.end_min = Number(to);
      const m = await api<CustomMethod>("/api/lab/custom/from-video", { method: "POST", body: JSON.stringify(body) }, VIDEO_WAIT_MS);
      setMsg({ ok: true, text: `Done: "${m.name}". Read the rules below, edit anything that's wrong, then approve it.` });
      setUrl("");
      refresh();
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Learn from a video">
      <p className="text-sm text-muted">Paste a public YouTube link of a trader explaining their method. The AI watches it and writes the method as clear rules. Nothing runs until you approve the rules and they pass the Lab test.</p>
      {methods.data && !methods.data.ai_connected && <p className="mt-2 text-sm text-warn">AI is not connected. Add your Gemini key on the server first.</p>}
      <div className="mt-3 space-y-3">
        <label className="block text-sm"><span className="text-ink/90">YouTube link</span>
          <input type="url" inputMode="url" placeholder="https://www.youtube.com/watch?v=..." value={url} onChange={(e) => setUrl(e.target.value)} className={input} /></label>
        <label className="flex items-center gap-2 text-sm text-ink/90">
          <input type="checkbox" checked={part} onChange={(e) => setPart(e.target.checked)} /> Only use part of the video
        </label>
        {part && (
          <div className="grid grid-cols-2 gap-3">
            <label className="block text-sm"><span className="text-ink/90">From minute</span>
              <input type="number" min={0} step={0.5} value={from} onChange={(e) => setFrom(e.target.value)} className={`num ${input}`} /></label>
            <label className="block text-sm"><span className="text-ink/90">To minute</span>
              <input type="number" min={0} step={0.5} value={to} onChange={(e) => setTo(e.target.value)} className={`num ${input}`} /></label>
          </div>
        )}
        <Button disabled={busy || url.trim().length < 10} onClick={learn}>{busy ? "Watching the video..." : "Watch and write rules"}</Button>
        {busy && <p className="text-xs text-muted">This can take up to 2 minutes. Keep this page open.</p>}
        {msg && <p className={`rounded-xl border p-3 text-sm ${msg.ok ? "border-up/30 bg-up/10 text-up" : "border-down/30 bg-down/10 text-down"}`}>{msg.text}</p>}
        <p className="text-xs text-muted">YouTube only (TikTok and Instagram can&apos;t be read). For videos longer than about 20 minutes, pick the part that explains the method. The AI can&apos;t copy reading charts by eye, news trading, or &quot;feel&quot;, and it will say so.</p>
      </div>
      <div className="mt-4">
        {methods.error && <ErrorNote error={methods.error} />}
        {!methods.data && !methods.error && <Skeleton className="h-20" />}
        {methods.data?.items.map((m) => <MethodCard key={m.id} m={m} onChange={refresh} />)}
      </div>
    </Card>
  );
}
