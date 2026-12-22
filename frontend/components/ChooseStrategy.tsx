"use client";
import { useState } from "react";
import { Button } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

type Choosable = {
  strategies: { strategy: string; name: string; timeframe: string; description: string; live_ok: boolean;
    why_not_live: string | null; verdicts: Record<string, string> }[];
  instruments: string[];
};

const VERDICT: Record<string, string> = {
  promising: "passed the Lab", weak: "Lab: weak", rejected: "Lab: lost money", insufficient_trades: "Lab: too few trades",
};
const sel = "mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2 text-sm outline-none focus:border-accent";

/** Switch on ANY strategy by the owner's choice. Not proven: paper, demo and signals only (real money stays locked). */
export function ChooseStrategy({ onDone }: { onDone: () => void }) {
  const list = usePolling(() => api<Choosable>("/api/trading/choosable"), 600000, "", "choosable");
  const [strategy, setStrategy] = useState("");
  const [pair, setPair] = useState("");
  const [sure, setSure] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const items = (list.data?.strategies ?? []).filter((s) => s.live_ok);
  const pairs = list.data?.instruments ?? [];
  const chosen = items.find((s) => s.strategy === strategy);
  const verdict = chosen && pair ? chosen.verdicts[pair] : undefined;

  const go = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await api<{ note: string | null }>("/api/trading/deployments", { method: "POST",
        body: JSON.stringify({ strategy, instrument: pair, your_choice: true }) });
      setMsg({ ok: true, text: r.note ?? "Strategy switched on." });
      setSure(false);
      onDone();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Request failed" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-4 rounded-xl border border-line p-3">
      <p className="text-sm font-medium">Switch on by my choice</p>
      <p className="mt-0.5 text-xs text-muted">Pick any strategy and pair, even one the Lab has not passed. It trades on paper, demo and signals
        with every risk check, so you can build a real record. It never uses real money.</p>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <label className="block text-sm"><span className="text-ink/90">Strategy</span>
          <select value={strategy} onChange={(e) => setStrategy(e.target.value)} className={sel}>
            <option value="">Choose...</option>
            {items.map((s) => <option key={s.strategy} value={s.strategy}>{s.name}</option>)}
          </select></label>
        <label className="block text-sm"><span className="text-ink/90">Pair</span>
          <select value={pair} onChange={(e) => setPair(e.target.value)} className={sel}>
            <option value="">Choose...</option>
            {pairs.map((p) => <option key={p} value={p}>{p.replace("_", "/")}</option>)}
          </select></label>
      </div>
      {chosen && <p className="mt-2 text-xs text-muted">{chosen.description}</p>}
      {chosen?.timeframe === "M15" && <p className="mt-1 text-xs text-accent-2">Uses limit orders: each setup becomes an order that waits for price to come back to the zone, only in the London (02:00–05:00) and New York (07:00–10:00) opens, New York time.</p>}
      {chosen && pair && (
        <p className={`mt-1 text-xs ${verdict === "promising" ? "text-up" : "text-warn"}`}>
          {verdict ? `On ${pair.replace("_", "/")}: ${VERDICT[verdict] ?? verdict}.` : `Not tested on ${pair.replace("_", "/")} in the Lab yet.`}
        </p>
      )}
      <label className="mt-3 flex items-start gap-2 text-sm text-ink/90">
        <input type="checkbox" className="mt-1" checked={sure} onChange={(e) => setSure(e.target.checked)} />
        <span>I understand this strategy is not proven and may lose on practice money.</span>
      </label>
      <Button className="mt-3" disabled={busy || !strategy || !pair || !sure} onClick={go}>{busy ? "Switching on..." : "Switch on"}</Button>
      {msg && <p className={`mt-2 text-sm ${msg.ok ? "text-up" : "text-down"}`}>{msg.text}</p>}
      {(list.data?.strategies ?? []).some((s) => !s.live_ok) && (
        <p className="mt-2 text-xs text-muted">Some strategies can&apos;t trade live yet: you can still test them in the Lab and see them on the chart.</p>
      )}
    </div>
  );
}
