"use client";
import Link from "next/link";
import PriceTable from "@/components/PriceTable";
import { Badge, Card, Dot, ErrorNote, Skeleton } from "@/components/ui";
import { api, CalendarResponse, PricesResponse, SessionsResponse, SystemStatus } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const MODE_LABEL: Record<string, string> = { analysis_only: "Analysis only", paper: "Paper trading", live: "Live trading" };

export default function OverviewPage() {
  const status = usePolling(() => api<SystemStatus>("/api/system/status"), 30000);
  const sessions = usePolling(() => api<SessionsResponse>("/api/market/sessions"), 30000);
  const prices = usePolling(() => api<PricesResponse>("/api/market/prices"), 3000);
  const cal = usePolling(() => api<CalendarResponse>("/api/calendar?days=2"), 300000);
  const s = status.data;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Overview</h1>
        <p className="text-sm text-muted">Platform status, trading sessions and live prices.</p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card title="Mode">
          {s ? <><p className="text-lg font-semibold">{MODE_LABEL[s.mode] ?? s.mode}</p>
            <p className="mt-1 text-xs text-muted">No orders can be placed in this mode.</p></> : <Skeleton className="h-10" />}
        </Card>
        <Card title="Data provider">
          {s ? <><div className="flex items-center gap-2"><Dot on={s.data_provider.configured} />
            <p className="text-lg font-semibold">{s.data_provider.configured ? "OANDA" : "Not connected"}</p></div>
            <p className="mt-1 text-xs text-muted">{s.data_provider.configured ? `${s.data_provider.environment} account` : <Link href="/settings" className="underline">Connect in Settings</Link>}</p></>
            : <Skeleton className="h-10" />}
        </Card>
        <Card title="Market">
          {sessions.data ? <><p className="text-lg font-semibold">{sessions.data.market_open ? "Open" : "Closed (weekend)"}</p>
            <p className="mt-1 text-xs text-muted">Spot FX: Sun 17:00 to Fri 17:00 New York</p></> : <Skeleton className="h-10" />}
        </Card>
        <Card title="Build phase">
          {s ? <><p className="text-lg font-semibold">Phase {s.phase.current}: {s.phase.name}</p>
            <p className="mt-1 text-xs text-muted">Next: {s.phase.next.split(" (")[0]}</p></> : <Skeleton className="h-10" />}
        </Card>
      </div>

      <Card title="Trading sessions">
        {sessions.error && <ErrorNote error={sessions.error} />}
        {sessions.data ? (
          <div className="grid gap-3 sm:grid-cols-4">
            {sessions.data.sessions.map((x) => (
              <div key={x.name} className={`rounded-xl border p-3 ${x.active ? "border-accent/40 bg-accent/10" : "border-line bg-panel-2"}`}>
                <div className="flex items-center justify-between"><p className="text-sm font-medium">{x.name}</p>{x.active ? <Badge tone="accent">Active</Badge> : <Badge>Closed</Badge>}</div>
                <p className="num mt-2 text-xl">{x.local_time}</p>
                <p className="text-xs text-muted">{x.hours}</p>
              </div>
            ))}
          </div>
        ) : !sessions.error && <Skeleton className="h-24" />}
      </Card>

      <Card title="Next high-impact events" right={<Link href="/calendar" className="text-xs text-accent-2 hover:underline">Calendar</Link>}>
        {cal.error && <ErrorNote error={cal.error} />}
        {cal.data && !cal.data.configured && <p className="text-sm text-warn">Economic calendar not connected, so news risk is unknown.</p>}
        {cal.data?.configured && (cal.data.events.filter((e) => e.minutes_away > -30).length === 0
          ? <p className="text-sm text-muted">No high-impact events in the next 2 days.</p>
          : <ul className="divide-y divide-line/60 text-sm">{cal.data.events.filter((e) => e.minutes_away > -30).slice(0, 4).map((e) => (
              <li key={e.time + e.title} className="flex items-center gap-3 py-2">
                <Badge tone="accent">{e.currency}</Badge><span className="flex-1">{e.title}</span>
                <span className="num text-xs text-muted">{new Date(e.time).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" })}</span>
              </li>))}</ul>)}
        {cal.loading && !cal.data && !cal.error && <Skeleton className="h-16" />}
      </Card>

      <Card title="Major pairs" right={<Link href="/markets" className="text-xs text-accent-2 hover:underline">All markets</Link>}>
        {prices.error && <ErrorNote error={prices.error} />}
        {prices.data && <PriceTable prices={prices.data.prices} compact />}
        {prices.loading && !prices.data && !prices.error && <Skeleton className="h-48" />}
      </Card>
    </div>
  );
}
