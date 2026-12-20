"use client";
import { useEffect, useState } from "react";
import { Button, Card } from "@/components/ui";
import { api, ApiError } from "@/lib/api";

type Row = {
  instrument: string; name: string; kind: string; kind_label: string; enabled: boolean; pip: number;
  typical_spread_pips: number; max_spread_pips: number; broker_dependent: boolean; priced: boolean;
  broker: null | { available: boolean; symbol: string | null; checked_at: string;
    specs: { min_units?: number; unit_step?: number; contract_size?: number; margin_rate?: number; source?: string } };
};
type Resp = { instruments: Row[]; kinds: Record<string, string>; active_account: string | null; note: string; problems?: string[] };

const ORDER = ["major", "minor", "exotic", "metal", "crypto"];

export default function InstrumentsCard() {
  const [d, setD] = useState<Resp | null>(null);
  const [on, setOn] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const load = (r: Resp) => { setD(r); setOn(new Set(r.instruments.filter((x) => x.enabled).map((x) => x.instrument))); };
  useEffect(() => { api<Resp>("/api/market/catalogue").then(load).catch((e) => setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Could not load instruments." })); }, []);

  const save = async () => {
    setBusy(true); setMsg(null);
    try { load(await api<Resp>("/api/market/catalogue", { method: "PUT", body: JSON.stringify({ enabled: [...on] }) })); setMsg({ ok: true, text: "Saved." }); }
    catch (e) { setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Could not save." }); }
    finally { setBusy(false); }
  };
  const refresh = async () => {
    setBusy(true); setMsg(null);
    try { const r = await api<Resp>("/api/market/catalogue/refresh", { method: "POST" }); load(r);
      setMsg(r.problems?.length ? { ok: false, text: r.problems.join(" ") } : { ok: true, text: "Broker lists and specs read again." }); }
    catch (e) { setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Could not refresh." }); }
    finally { setBusy(false); }
  };

  if (!d) return <Card title="Instruments"><p className="text-sm text-muted">{msg?.text ?? "Loading..."}</p></Card>;
  const flip = (s: string) => { const n = new Set(on); if (n.has(s)) n.delete(s); else n.add(s); setOn(n); };
  const changed = d.instruments.some((x) => x.enabled !== on.has(x.instrument));
  return (
    <Card title="Instruments" right={<span className="text-xs text-muted">{on.size} chosen (max 20)</span>}>
      <div className="space-y-4 text-sm">
        <p className="text-muted">Pick what Forex AI watches, analyses and may trade. New trades are blocked on anything switched off.
          {d.active_account ? ` Availability and contract sizes come from ${d.active_account}.` : " Availability comes from the platform's OANDA data account."}</p>
        {ORDER.filter((k) => d.instruments.some((x) => x.kind === k)).map((k) => (
          <div key={k}>
            <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">{d.kinds[k]}</p>
            <div className="flex flex-wrap gap-2">
              {d.instruments.filter((x) => x.kind === k).map((x) => {
                const offered = x.broker ? x.broker.available : x.priced;
                return (
                  <button key={x.instrument} type="button" disabled={!offered && !on.has(x.instrument)}
                    onClick={() => { flip(x.instrument); setOpen(x.instrument); }}
                    title={offered ? `Typical spread ${x.typical_spread_pips} pips` : "Not offered by the broker/data account"}
                    className={`rounded-lg border px-2.5 py-1.5 text-xs ${on.has(x.instrument) ? "border-accent bg-accent/15 text-text" : "border-line text-muted"} ${!offered ? "line-through opacity-50" : ""}`}>
                    {x.name}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
        {open && (() => {
          const x = d.instruments.find((r) => r.instrument === open)!;
          const s = x.broker?.specs;
          return (
            <div className="rounded-xl bg-panel-2 p-3 text-xs text-muted">
              <p className="font-medium text-text">{x.name}</p>
              <p>Pip {x.pip} · typical spread {x.typical_spread_pips} pips · trades blocked above {x.max_spread_pips} pips{x.kind === "exotic" ? " · wide spreads, try on demo first" : ""}</p>
              {s ? <p>{s.source}: smallest size {s.min_units} units, step {s.unit_step}{s.contract_size ? `, 1 lot = ${s.contract_size} units` : ""}{s.margin_rate ? `, margin ${(s.margin_rate * 100).toFixed(1)}%` : ""}</p>
                : <p>{x.priced ? "Broker specs not read yet (press Refresh)." : "Not offered by the data account."}</p>}
              {x.broker_dependent && <p>Only available where your broker lists it. Not a crypto-trading platform: one instrument, treated like any CFD.</p>}
            </div>
          );
        })()}
        <div className="flex flex-wrap gap-2">
          <Button onClick={save} disabled={busy || !changed || on.size === 0 || on.size > 20}>{busy ? "Saving..." : "Save instruments"}</Button>
          <Button variant="ghost" onClick={refresh} disabled={busy}>Refresh broker lists</Button>
        </div>
        {msg && <p className={msg.ok ? "text-up" : "text-down"}>{msg.text}</p>}
        <p className="text-xs text-muted">{d.note}</p>
      </div>
    </Card>
  );
}
