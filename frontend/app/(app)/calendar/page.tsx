"use client";
import { useState } from "react";
import { Badge, Button, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError, CalendarResponse } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const CCYS = ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD"];
const REASON: Record<string, string> = {
  fresh: "Up to date (refreshes once a day to stay inside the free plan).",
  budget: "Daily or monthly free limit reached. Showing stored events.",
  not_configured: "Not connected.",
  error: "Last refresh failed.",
  backoff: "Last refresh failed; waiting an hour before trying again to protect the free limit.",
};

function when(iso: string) {
  const d = new Date(iso);
  return { day: d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" }),
           time: d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) };
}

export default function CalendarPage() {
  const [ccy, setCcy] = useState<string | null>(null);
  const cal = usePolling(() => api<CalendarResponse>(`/api/calendar${ccy ? `?currency=${ccy}` : ""}`), 300000, ccy ?? "all");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const d = cal.data;

  const refresh = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await api<{ refresh: { refreshed: boolean; reason?: string; message?: string } }>("/api/calendar/refresh", { method: "POST" });
      setMsg(r.refresh.refreshed ? "Calendar updated." : r.refresh.message || REASON[r.refresh.reason || ""] || "Not refreshed.");
      cal.refresh();
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : "Refresh failed");
    } finally {
      setBusy(false);
    }
  };

  const groups: Record<string, CalendarResponse["events"]> = {};
  d?.events.forEach((e) => { (groups[when(e.time).day] ||= []).push(e); });

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Economic Calendar</h1>
        <p className="text-sm text-muted">High-impact releases for the next 7 days, in your local time. Pairs are marked &quot;stand aside&quot; 30 minutes either side of these.</p>
      </div>
      {cal.error && <ErrorNote error={cal.error} />}

      {d && !d.configured && (
        <Card title="Not connected">
          <p className="text-sm text-muted">Get a free developer key at financecalendar.com/api, then add it to the backend as <code className="text-ink">FINANCE_CALENDAR_API_KEY</code> (Vercel → forex-ai-api → Settings → Environment Variables) and redeploy. Until then, news risk shows as unknown.</p>
        </Card>
      )}

      {d?.configured && (
        <Card title="Source" right={<Button variant="ghost" onClick={refresh} disabled={busy}>{busy ? "Refreshing..." : "Refresh now"}</Button>}>
          <div className="space-y-1 text-sm">
            <p>{d.refresh.refreshed ? "Just refreshed." : REASON[d.refresh.reason || ""] ?? ""}{(d.refresh.reason === "error" || d.refresh.reason === "backoff") && d.refresh.message ? ` ${d.refresh.message}` : ""}</p>
            {d.refresh.truncated && <p className="text-warn">The provider cut off part of the list (free plan returns 20 events per request).</p>}
            {(d.refresh.skipped ?? 0) > 0 && <p className="text-warn">{d.refresh.skipped} event(s) skipped because their time or impact was unclear.</p>}
            <p className="text-xs text-muted">Free plan use: {d.usage.calls_today}/{d.usage.daily_limit} today · {d.usage.calls_this_month}/{d.usage.monthly_limit} this month{d.usage.last_success_at ? ` · last update ${new Date(d.usage.last_success_at).toLocaleString()}` : ""}</p>
            {msg && <p className="text-accent-2">{msg}</p>}
          </div>
        </Card>
      )}

      {d?.configured && (
        <Card title="Upcoming">
          <div className="mb-4 flex flex-wrap gap-2">
            {[null, ...CCYS].map((c) => (
              <button key={c ?? "all"} onClick={() => setCcy(c)}
                className={`rounded-lg border px-3 py-1 text-xs ${ccy === c ? "border-accent bg-accent/15 text-accent-2" : "border-line text-muted hover:text-ink"}`}>{c ?? "All"}</button>
            ))}
          </div>
          {Object.keys(groups).length === 0 && <p className="text-sm text-muted">No high-impact events stored for this period.</p>}
          <div className="space-y-4">
            {Object.entries(groups).map(([day, evs]) => (
              <div key={day}>
                <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{day}</p>
                <ul className="divide-y divide-line/60">
                  {evs.map((e) => (
                    <li key={e.time + e.title} className="flex items-center gap-3 py-2 text-sm">
                      <span className="num w-[4.5rem] shrink-0 whitespace-nowrap text-muted">{e.all_day ? "All day" : when(e.time).time}</span>
                      <Badge tone="accent">{e.currency}</Badge>
                      <span className="flex-1">{e.title}</span>
                      {e.minutes_away >= -30 && e.minutes_away <= 30 && <Badge tone="down">Now</Badge>}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </Card>
      )}
      {cal.loading && !d && !cal.error && <Skeleton className="h-64" />}
    </div>
  );
}
