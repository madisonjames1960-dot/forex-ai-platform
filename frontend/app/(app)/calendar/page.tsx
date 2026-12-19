"use client";
import { useEffect, useState } from "react";
import { Badge, Button, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError, CalendarResponse, savedUser } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const CCYS = ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD"];
const SOURCE: Record<string, string> = { forexfactory: "Forex Factory weekly calendar (free, this week's events)",
  financecalendar: "Finance Calendar" };
const REASON: Record<string, string> = {
  fresh: "Up to date. The app checks for changes every few hours.",
  budget: "Today's check limit is reached. Showing stored events.",
  not_configured: "Not connected.",
  error: "Last refresh failed.",
  backoff: "Last refresh failed; trying again in an hour.",
};

function when(iso: string) {
  const d = new Date(iso);
  return { day: d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" }),
           time: d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) };
}

export default function CalendarPage() {
  const [ccy, setCcy] = useState<string | null>(null);
  const cal = usePolling(() => api<CalendarResponse>(`/api/calendar${ccy ? `?currency=${ccy}` : ""}`), 300000, ccy ?? "all", "calendar");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [owner, setOwner] = useState(false);
  const [openEv, setOpenEv] = useState<string | null>(null);
  useEffect(() => { queueMicrotask(() => setOwner(savedUser.get()?.role === "owner")); }, []);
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
  // High and medium impact only; low-impact releases rarely move prices.
  d?.events.filter((e) => e.impact !== "low" || e.all_day).forEach((e) => { (groups[when(e.time).day] ||= []).push(e); });

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Economic Calendar</h1>
        <p className="text-sm text-muted">High and medium impact releases, in your local time. No trade opens 30 minutes either side of a high-impact release for that currency.</p>
      </div>
      {cal.error && <ErrorNote error={cal.error} />}

      {d && !d.configured && (
        <Card title="Not connected">
          <p className="text-sm text-muted">The calendar is switched off on the server (CALENDAR_PROVIDER). Until it is on, news risk shows as unknown and no trade can open.</p>
        </Card>
      )}

      {d?.configured && (
        <Card title="Source" right={owner && <Button variant="ghost" onClick={refresh} disabled={busy}>{busy ? "Refreshing..." : "Refresh now"}</Button>}>
          <div className="space-y-1 text-sm">
            <p className="font-medium">{SOURCE[d.usage.provider] ?? d.usage.provider}</p>
            <p>{d.refresh.refreshed ? "Just refreshed." : REASON[d.refresh.reason || ""] ?? ""}{(d.refresh.reason === "error" || d.refresh.reason === "backoff") && d.refresh.message ? ` ${d.refresh.message}` : ""}</p>
            {d.refresh.truncated && <p className="text-warn">The provider cut off part of the list (free plan returns 20 events per request).</p>}
            {(d.refresh.skipped ?? 0) > 0 && <p className="text-warn">{d.refresh.skipped} event(s) skipped because their time or impact was unclear.</p>}
            <p className="text-xs text-muted">Checks today: {d.usage.calls_today}/{d.usage.daily_limit}{d.usage.last_success_at ? ` · last update ${new Date(d.usage.last_success_at).toLocaleString()}` : ""}</p>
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
          {Object.keys(groups).length === 0 && <p className="text-sm text-muted">No high or medium impact events stored for this period.</p>}
          {d.limits && <p className="mb-3 text-xs text-muted">Tap an event to see what it means. {d.limits.join(" ")}</p>}
          <div className="space-y-4">
            {Object.entries(groups).map(([day, evs]) => (
              <div key={day}>
                <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{day}</p>
                <ul className="divide-y divide-line/60">
                  {evs.map((e) => {
                    const k = e.time + e.title;
                    const isOpen = openEv === k;
                    const x = e.explained;
                    return (
                    <li key={k} className="py-2 text-sm">
                      <button onClick={() => setOpenEv(isOpen ? null : k)} aria-expanded={isOpen} disabled={!x || e.all_day} className="flex w-full items-center gap-3 text-left">
                        <span className="num w-[4.5rem] shrink-0 whitespace-nowrap text-muted">{e.all_day ? "All day" : when(e.time).time}</span>
                        <Badge tone="accent">{e.currency}</Badge>
                        <span className="flex-1">{e.title}{(e.forecast || e.previous) && <span className="block text-xs text-muted">Expected {e.forecast ?? "–"} · last {e.previous ?? "–"}{e.actual ? ` · actual ${e.actual}` : ""}</span>}</span>
                        {!e.all_day && <Badge tone={e.impact === "high" ? "down" : "warn"}>{e.impact === "high" ? "High" : "Medium"}</Badge>}
                        {e.impact === "high" && !e.all_day && e.minutes_away >= -30 && e.minutes_away <= 30 && <Badge tone="down">Now</Badge>}
                      </button>
                      {isOpen && x && (
                        <div className="mt-2 space-y-1.5 rounded-xl border border-line bg-bg/40 p-3 text-sm">
                          <p><span className="text-muted">What it is: </span>{x.what}</p>
                          <p><span className="text-muted">Why it matters for the {x.currency_name}: </span>{x.why_it_matters}</p>
                          <p><span className="text-muted">Expected: </span>{x.expected} <span className="text-muted">Result: </span>{x.actual}</p>
                          <p className="text-xs text-ink/80">{x.how_to_read}</p>
                          <p className="text-xs text-warn">{x.caution}</p>
                        </div>
                      )}
                    </li>
                    );
                  })}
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
