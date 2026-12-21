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
      const r = await api<Partial<CustomMethod>>(`/api/lab/custom/${m.id}/${path}`, { method: "POST" }, path === "retry" ? VIDEO_WAIT_MS : undefined);
      setMsg(r?.learn_error ? { ok: false, text: `Still not read: ${r.learn_error}` } : { ok: true, text: ok });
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
        {m.source_url.startsWith("http")
          ? <>From <a href={m.source_url} target="_blank" rel="noopener noreferrer" className="text-accent-2 hover:underline">{m.video_title || "the video"}</a></>
          : m.source_url.startsWith("file:") ? <>From your file {m.source_url.slice(5)}</> : <>Written by you</>}
        {" · "}version {m.version}
      </p>
      {m.summary && <p className="mt-2 text-sm text-ink/90">{m.summary}</p>}
      {m.notes.failed && !m.plain ? (
        <div className="mt-2 rounded-xl border border-warn/30 bg-warn/10 p-3 text-sm text-warn">
          <p>Saved, but the AI couldn&apos;t read it yet: {m.notes.failed}</p>
          {m.source_url.startsWith("file:")
            ? <p className="mt-1 text-xs">The file itself isn&apos;t kept. Upload it again to retry.</p>
            : <Button className="mt-2" disabled={busy} onClick={() => act("retry", "Read again. Check the rules below.")}>{busy ? "Reading..." : "Try again"}</Button>}
        </div>
      ) : m.plain ? (
        <div className="mt-2 space-y-2">
          <List title="Buy when all of these are true" items={m.plain.buy} />
          <List title="Sell when all of these are true" items={m.plain.sell} />
          <p className="text-sm"><span className="text-muted">Stop: </span>{m.plain.stop}</p>
          <p className="text-sm"><span className="text-muted">Exit: </span>{m.plain.exit}</p>
          <p className="text-sm"><span className="text-muted">When: </span>{m.plain.sessions.join(", ")} · checked when each 1-hour candle closes</p>
        </div>
      ) : (
        <p className="mt-2 text-sm text-warn">{m.problem ?? "No rules could be written from this, so it can't be tested."}</p>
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
          {m.plain && <span className="self-center text-xs text-muted">See it on any pair&apos;s chart: Markets → pair → &quot;Show a strategy&quot;.</span>}
          <Button variant="ghost" disabled={busy} onClick={() => (confirm ? act("discard", "Discarded.") : setConfirm(true))}
            className={confirm ? "text-down" : ""}>{confirm ? "Tap again to discard" : "Discard"}</Button>
        </div>
      )}
    </div>
  );
}

type Mode = "video" | "text" | "file";

function readFile(f: File): Promise<string> {
  return new Promise((ok, bad) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result));
    r.onerror = () => bad(new Error("The file couldn't be read."));
    if (f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf")) r.readAsDataURL(f);
    else r.readAsText(f);
  });
}

export function LearnFromVideo({ onStrategiesChanged }: { onStrategiesChanged: () => void }) {
  const methods = usePolling(() => api<{ items: CustomMethod[]; ai_connected: boolean }>("/api/lab/custom"), 600000, "", "lab-custom");
  const [mode, setMode] = useState<Mode>("video");
  const [url, setUrl] = useState("");
  const [part, setPart] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [text, setText] = useState("");
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const refresh = () => { methods.refresh(); onStrategiesChanged(); };
  const done = (m: CustomMethod) => {
    if (m.learn_error) {
      setMsg({ ok: false, text: `Saved, but the AI couldn't read it yet: ${m.learn_error} It's in the list below with a "Try again" button.` });
    } else {
      setMsg({ ok: true, text: `Done: "${m.name}". Read the rules below, edit anything that's wrong, then approve it.` });
    }
  };
  const send = async () => {
    setBusy(true);
    setMsg(null);
    try {
      let m: CustomMethod;
      if (mode === "video") {
        const body: Record<string, unknown> = { url: url.trim() };
        if (part && from !== "") body.start_min = Number(from);
        if (part && to !== "") body.end_min = Number(to);
        m = await api<CustomMethod>("/api/lab/custom/from-video", { method: "POST", body: JSON.stringify(body) }, VIDEO_WAIT_MS);
        setUrl("");
      } else if (mode === "text") {
        m = await api<CustomMethod>("/api/lab/custom/from-text", { method: "POST", body: JSON.stringify({ text: text.trim(), name: name.trim() }) }, VIDEO_WAIT_MS);
        setText("");
      } else {
        if (!file) return;
        if (file.size > 3_500_000) throw new ApiError(413, "That file is too big (3.5 MB at most). Upload only the pages about the strategy.");
        const content = await readFile(file);
        if (content.startsWith("data:")) {
          m = await api<CustomMethod>("/api/lab/custom/from-file", { method: "POST",
            body: JSON.stringify({ file_name: file.name, data_base64: content.slice(content.indexOf(",") + 1), name: name.trim() }) }, VIDEO_WAIT_MS);
        } else {
          if (content.trim().length < 20) throw new ApiError(422, "The file is almost empty.");
          m = await api<CustomMethod>("/api/lab/custom/from-text", { method: "POST",
            body: JSON.stringify({ text: content.trim().slice(0, 20000), name: name.trim() || file.name.replace(/\.[^.]+$/, "") }) }, VIDEO_WAIT_MS);
        }
        setFile(null);
      }
      done(m);
      refresh();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error && !(e instanceof ApiError) ? e.message : errText(e) });
    } finally {
      setBusy(false);
    }
  };
  const ready = mode === "video" ? url.trim().length >= 10 : mode === "text" ? text.trim().length >= 20 : !!file;
  const TABS: [Mode, string][] = [["video", "YouTube video"], ["text", "Write it"], ["file", "Upload a file"]];

  return (
    <Card title="Add your own strategy">
      <p className="text-sm text-muted">Give the AI a strategy three ways: a YouTube video, your own words, or a file. It writes the method as clear rules. You can see where the rules play out on any chart. Nothing trades until you approve the rules and they pass the Lab test.</p>
      {methods.data && !methods.data.ai_connected && <p className="mt-2 text-sm text-warn">AI is not connected. Add your Gemini key on the server first.</p>}
      <div className="mt-3 flex flex-wrap gap-1 rounded-xl border border-line bg-bg p-1">
        {TABS.map(([k, label]) => (
          <button key={k} type="button" onClick={() => { setMode(k); setMsg(null); }} aria-pressed={mode === k}
            className={`flex-1 rounded-lg px-3 py-1.5 text-xs font-medium ${mode === k ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>{label}</button>
        ))}
      </div>
      <div className="mt-3 space-y-3">
        {mode === "video" && (
          <>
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
            <p className="text-xs text-muted">YouTube only (TikTok and Instagram can&apos;t be read). For videos longer than about 20 minutes, pick the part that explains the method. The link is saved even if the AI is busy, so you can try again.</p>
          </>
        )}
        {mode !== "video" && (
          <label className="block text-sm"><span className="text-ink/90">Name (optional)</span>
            <input value={name} maxLength={80} placeholder="e.g. London breakout" onChange={(e) => setName(e.target.value)} className={input} /></label>
        )}
        {mode === "text" && (
          <>
            <label className="block text-sm"><span className="text-ink/90">Your strategy in plain words</span>
              <textarea value={text} maxLength={20000} rows={7} onChange={(e) => setText(e.target.value)} className={input}
                placeholder={"Example: Buy when the 20 EMA is above the 50 EMA and RSI drops below 40, then closes back above it. Only in the London session. Stop below the last swing low. Take profit at 2 times the risk. Sell is the opposite."} /></label>
            <p className="text-xs text-muted">Say when to buy, when to sell, where the stop goes and when to take profit. The clearer it is, the closer the rules will be to what you mean.</p>
          </>
        )}
        {mode === "file" && (
          <>
            <label className="block text-sm"><span className="text-ink/90">File (.txt, .md or .pdf, up to 3.5 MB)</span>
              <input type="file" accept=".txt,.md,.pdf,text/plain,text/markdown,application/pdf" onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                className="mt-1 block w-full text-sm text-muted file:mr-3 file:rounded-lg file:border-0 file:bg-accent file:px-3 file:py-1.5 file:text-white" /></label>
            <p className="text-xs text-muted">For a long PDF, upload only the pages about the strategy. Pictures of charts inside a PDF are read too, but clear written rules work best.</p>
          </>
        )}
        <Button disabled={busy || !ready} onClick={send}>
          {busy ? (mode === "video" ? "Watching the video..." : "Reading...") : mode === "video" ? "Watch and write rules" : "Read and write rules"}
        </Button>
        {busy && <p className="text-xs text-muted">This can take up to 2 minutes. Keep this page open.</p>}
        {msg && <p className={`rounded-xl border p-3 text-sm ${msg.ok ? "border-up/30 bg-up/10 text-up" : "border-down/30 bg-down/10 text-down"}`}>{msg.text}</p>}
        <p className="text-xs text-muted">The AI can&apos;t copy reading charts by eye, news trading, or &quot;feel&quot;, and it will say so.</p>
      </div>
      <div className="mt-4">
        {methods.error && <ErrorNote error={methods.error} />}
        {!methods.data && !methods.error && <Skeleton className="h-20" />}
        {methods.data?.items.map((m) => <MethodCard key={m.id} m={m} onChange={refresh} />)}
      </div>
    </Card>
  );
}
