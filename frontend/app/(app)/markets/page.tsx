"use client";
import PriceTable from "@/components/PriceTable";
import { Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, PricesResponse } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

export default function MarketsPage() {
  const prices = usePolling(() => api<PricesResponse>("/api/market/prices"), 2000, "", "prices");
  const d = prices.data;
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Markets</h1>
        <p className="text-sm text-muted">Live bid/ask from your data provider. Refreshes every 2 seconds. Tap a pair for its chart.</p>
      </div>
      <Card title="Monitored pairs" right={d && <span className="text-xs text-muted">Source: {d.source.toUpperCase()}</span>}>
        {prices.error && <div className="mb-3"><ErrorNote error={prices.error} /></div>}
        {d && <PriceTable prices={d.prices} />}
        {d && d.missing.length > 0 && (
          <p className="mt-3 text-xs text-warn">No usable price right now for: {d.missing.map((m) => m.replace("_", "/")).join(", ")}. Nothing is filled in for them.</p>
        )}
        {prices.loading && !d && !prices.error && <Skeleton className="h-64" />}
      </Card>
      <p className="text-xs text-muted">Spread is shown in pips. &quot;Stale&quot; means the price has not changed for over 30 seconds while the market is open. Later phases will refuse to trade on stale data.</p>
    </div>
  );
}
