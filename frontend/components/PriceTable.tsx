"use client";
import Link from "next/link";
import { decimals, Price } from "@/lib/api";
import { Badge } from "./ui";

function age(s: number) {
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  return `${Math.round(s / 3600)}h ago`;
}

function StatusBadge({ p }: { p: Price }) {
  if (!p.market_open) return <Badge>Market closed</Badge>;
  if (p.stale) return <Badge tone="warn">Stale</Badge>;
  if (!p.tradeable) return <Badge tone="warn">Not tradeable</Badge>;
  return <Badge tone="up">Live</Badge>;
}

export default function PriceTable({ prices, compact = false }: { prices: Price[]; compact?: boolean }) {
  return (
    <div className="-mx-4 overflow-x-auto sm:mx-0">
      <table className="w-full min-w-[520px] text-sm">
        <thead>
          <tr className="border-b border-line text-left text-xs text-muted">
            <th className="px-4 py-2 font-medium sm:pl-0">Pair</th>
            <th className="px-2 py-2 text-right font-medium">Bid</th>
            <th className="px-2 py-2 text-right font-medium">Ask</th>
            <th className="px-2 py-2 text-right font-medium">Spread</th>
            {!compact && <th className="px-2 py-2 text-right font-medium">Updated</th>}
            <th className="px-4 py-2 text-right font-medium sm:pr-0">Status</th>
          </tr>
        </thead>
        <tbody>
          {prices.map((p) => (
            <tr key={p.instrument} className="border-b border-line/60 last:border-0 hover:bg-white/[0.02]">
              <td className="px-4 py-3 sm:pl-0">
                <Link href={`/markets/${p.instrument}`} className="font-medium hover:text-accent-2">{p.name}</Link>
              </td>
              <td className="num px-2 py-3 text-right">{p.bid.toFixed(decimals(p.instrument))}</td>
              <td className="num px-2 py-3 text-right">{p.ask.toFixed(decimals(p.instrument))}</td>
              <td className="num px-2 py-3 text-right text-muted">{p.spread_pips.toFixed(1)}</td>
              {!compact && <td className="px-2 py-3 text-right text-xs text-muted">{age(p.age_seconds)}</td>}
              <td className="px-4 py-3 text-right sm:pr-0"><StatusBadge p={p} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
