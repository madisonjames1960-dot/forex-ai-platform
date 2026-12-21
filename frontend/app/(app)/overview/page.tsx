"use client";
import Link from "next/link";
import { useState } from "react";
import { BriefingCard } from "@/components/intel";
import { AccountPanel, ChartPanel, RiskMeterPanel, SessionsPanel, TerminalTabs, Watchlist } from "@/components/terminal";
import { Card, Dot, Skeleton } from "@/components/ui";
import { api, RiskUsage, SessionsResponse, SystemStatus, TradingOverview, WatchRow } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const MODE_LABEL: Record<string, string> = { analysis_only: "Trading off (analysis only)", paper: "Trading on", live: "Trading on" };
const MODE_NOTE: Record<string, string> = {
  analysis_only: "No orders can be placed in this mode.",
  paper: "Practice trades only. No real money.",
  live: "Live trading is blocked on this platform.",
};

export default function OverviewPage() {
  const status = usePolling(() => api<SystemStatus>("/api/system/status"), 30000, "", "status");
  const sessions = usePolling(() => api<SessionsResponse>("/api/market/sessions"), 30000, "", "sessions");
  const watch = usePolling(() => api<{ pairs: WatchRow[] }>("/api/market/watchlist"), 5000, "", "watchlist");
  const ov = usePolling(() => api<TradingOverview>("/api/trading/overview"), 8000, "", "trading-overview");
  const risk = usePolling(() => api<RiskUsage>("/api/risk/usage"), 15000, "", "risk-usage");
  const [pair, setPair] = useState("EUR_USD");
  const s = status.data;
  const rows = watch.data?.pairs ?? null;

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Overview</h1>
        <p className="text-sm text-muted">Live prices, your account and risk in one place.</p>
      </div>

      <BriefingCard compact />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Card title="Mode" className="p-3! sm:p-4!">
          {s ? <><p className="font-semibold sm:text-lg">{MODE_LABEL[s.mode] ?? s.mode}</p>
            <p className="mt-1 text-xs text-muted">{MODE_NOTE[s.mode] ?? ""}</p></> : <Skeleton className="h-10" />}
        </Card>
        <Card title="Data provider" className="p-3! sm:p-4!">
          {s ? <><div className="flex items-center gap-2"><Dot on={s.data_provider.configured} />
            <p className="font-semibold sm:text-lg">{s.data_provider.configured ? "OANDA" : "Not connected"}</p></div>
            <p className="mt-1 text-xs text-muted">{s.data_provider.configured ? `${s.data_provider.environment} account` : <Link href="/settings" className="underline">Connect in Settings</Link>}</p></>
            : <Skeleton className="h-10" />}
        </Card>
        <Card title="Market" className="p-3! sm:p-4!">
          {sessions.data ? <><p className="font-semibold sm:text-lg">{sessions.data.market_open ? "Open" : "Closed (weekend)"}</p>
            <p className="mt-1 text-xs text-muted">Sun 17:00 to Fri 17:00 New York</p></> : <Skeleton className="h-10" />}
        </Card>
        <Card title="Build phase" className="p-3! sm:p-4!">
          {s ? <><p className="font-semibold sm:text-lg">Phase {s.phase.current}: {s.phase.name}</p>
            <p className="mt-1 text-xs text-muted">Next: {s.phase.next.split(" (")[0]}</p></> : <Skeleton className="h-10" />}
        </Card>
      </div>

      {/* Desktop: three columns like a trading terminal. Phone: one column, chart first. */}
      <div className="grid gap-4 xl:grid-cols-[280px_minmax(0,1fr)_320px]">
        <div className="order-2 xl:order-1">
          <Watchlist rows={rows} error={watch.error} selected={pair} onSelect={setPair} />
        </div>
        <div className="order-1 min-w-0 xl:order-2">
          <ChartPanel pair={pair} row={rows?.find((r) => r.instrument === pair)} />
        </div>
        <div className="order-3 space-y-4">
          <AccountPanel account={ov.data?.account ?? null} broker={ov.data?.broker.name ?? null} label={ov.data?.label ?? null} error={ov.error} />
          <RiskMeterPanel usage={risk.data} error={risk.error} />
          <div className="hidden xl:block"><SessionsPanel data={sessions.data} error={sessions.error} /></div>
        </div>
      </div>

      <TerminalTabs positions={ov.data?.open_positions ?? null} posError={ov.error} />
      <div className="xl:hidden"><SessionsPanel data={sessions.data} error={sessions.error} /></div>
    </div>
  );
}
