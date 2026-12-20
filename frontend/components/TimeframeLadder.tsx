"use client";
import { useState } from "react";
import { BiasBadge } from "./analysis";
import { Badge, ErrorNote, Skeleton } from "./ui";
import { api } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

type Row = { timeframe: string; label: string; ok: boolean; reason?: string | null; bias?: string; regime?: string;
  adx?: number | null; rsi?: number | null; atr_pips?: number; volatility?: string; structure?: string };
type Ladder = { timeframes: Row[]; verdict: string; summary: string; bullish: number; bearish: number; checked: number };

const BASE = "W,D,H4,H1,M30,M15";

/** Every timeframe from weekly down, highest first. 5-min and 1-min are fetched only when switched on. */
export default function TimeframeLadder({ pair }: { pair: string }) {
  const [fast, setFast] = useState(false);
  const tfs = fast ? `${BASE},M5,M1` : BASE;
  const r = usePolling(() => api<Ladder>(`/api/analysis/${pair}/ladder?tfs=${tfs}`), fast ? 30000 : 120000, `${pair}-${tfs}`, "ladder");
  return (
    <div>
      <label className="mb-3 flex items-center gap-2 text-sm">
        <input type="checkbox" className="accent-accent" checked={fast} onChange={(e) => setFast(e.target.checked)} />
        Include 5-min and 1-min <span className="text-xs text-muted">(fetched only while on; very noisy)</span>
      </label>
      {r.error ? <ErrorNote error={r.error} /> : !r.data ? <Skeleton className="h-56" /> : (
        <>
          <p className="mb-3 text-sm">{r.data.summary}</p>
          <div className="-mx-4 overflow-x-auto sm:mx-0">
            <table className="w-full min-w-[520px] text-sm">
              <thead><tr className="border-b border-line text-left text-xs text-muted">
                <th className="px-4 py-2 font-medium sm:pl-0">Timeframe</th><th className="px-2 font-medium">Bias</th>
                <th className="px-2 font-medium">Market</th><th className="px-2 text-right font-medium">ADX</th>
                <th className="px-2 text-right font-medium">RSI</th><th className="px-4 text-right font-medium sm:pr-0">Normal move</th></tr></thead>
              <tbody>
                {r.data.timeframes.map((x) => (
                  <tr key={x.timeframe} className="border-b border-line/60 last:border-0">
                    <td className="px-4 py-1.5 sm:pl-0">{x.label}</td>
                    {x.ok ? <>
                      <td className="px-2"><BiasBadge bias={x.bias} /></td>
                      <td className="px-2 text-muted">{x.regime}{x.volatility && x.volatility !== "normal" ? <> · <Badge tone="warn">{x.volatility} volatility</Badge></> : null}</td>
                      <td className="num px-2 text-right">{x.adx ?? "–"}</td>
                      <td className="num px-2 text-right">{x.rsi ?? "–"}</td>
                      <td className="num px-4 text-right sm:pr-0">{x.atr_pips} pips</td>
                    </> : <td colSpan={5} className="px-2 text-xs text-muted">{x.reason ?? "No data"}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-xs text-muted">Bias comes from price structure, trend strength and moving averages on finished candles only. &quot;Normal move&quot; is the ATR: a typical candle&apos;s range.</p>
        </>
      )}
    </div>
  );
}
