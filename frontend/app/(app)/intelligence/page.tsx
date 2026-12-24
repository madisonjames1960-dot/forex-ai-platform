"use client";
import Link from "next/link";
import { useState } from "react";
import { alignmentLabel, BiasBadge, CandidateCard, ChecksList, StatusBadge } from "@/components/analysis";
import { BriefingCard, ConditionsCard } from "@/components/intel";
import { Badge, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, ScanResponse } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

export default function IntelligencePage() {
  const scan = usePolling(() => api<ScanResponse>("/api/analysis/scan"), 300000, "", "scan");
  const [open, setOpen] = useState<string | null>(null);
  const d = scan.data;
  const totalCands = d?.pairs.reduce((n, p) => n + p.candidates.length, 0) ?? 0;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Market Intelligence</h1>
        <p className="text-sm text-muted">What the market is doing, in plain words, and the detailed checks behind it.</p>
      </div>

      <BriefingCard />
      <ConditionsCard />
      <h2 className="pt-2 text-sm font-semibold uppercase tracking-wide text-muted">Detailed checks and setup ideas</h2>

      {d && <p className="rounded-xl border border-accent/30 bg-accent/10 p-3 text-sm text-ink/90">{d.disclaimer}</p>}
      {d && !d.calendar_connected && (
        <p className="rounded-xl border border-warn/30 bg-warn/10 p-3 text-sm text-warn">Economic calendar is not connected, so news risk is unknown. <Link href="/calendar" className="underline">Calendar</Link></p>
      )}
      {scan.error && <ErrorNote error={scan.error} />}
      {scan.loading && !d && !scan.error && <Skeleton className="h-96" />}

      {d && (
        <Card title="Pairs" right={<span className="text-xs text-muted">{totalCands} candidate{totalCands === 1 ? "" : "s"} · {new Date(d.generated_at).toLocaleTimeString()}</span>}>
          <div className="divide-y divide-line/60">
            {d.pairs.map((p) => {
              const isOpen = open === p.instrument;
              return (
                <div key={p.instrument} className="py-3">
                  <button onClick={() => setOpen(isOpen ? null : p.instrument)} className="flex w-full flex-wrap items-center gap-x-4 gap-y-2 text-left" aria-expanded={isOpen}>
                    <span className="w-20 font-medium">{p.instrument.replace("_", "/")}</span>
                    <StatusBadge status={p.conditions.status} />
                    <span className="flex items-center gap-1 text-xs text-muted">D <BiasBadge bias={p.biases.D} /> 4h <BiasBadge bias={p.biases.H4} /> 1h <BiasBadge bias={p.biases.H1} /></span>
                    <span className="hidden text-xs text-muted md:inline">4h {p.regime_h4 ?? "?"} · 1h vol {p.volatility_h1 ?? "?"}</span>
                    <span className="ml-auto flex items-center gap-2">
                      {p.candidates.length > 0 && <Badge tone="accent">{p.candidates.length} idea{p.candidates.length > 1 ? "s" : ""}</Badge>}
                      <span className="text-muted">{isOpen ? "−" : "+"}</span>
                    </span>
                  </button>
                  {isOpen && (
                    <div className="mt-3 grid gap-4 lg:grid-cols-2">
                      <div className="space-y-3">
                        <p className="text-sm text-ink/90">{p.summary}</p>
                        <p className="text-xs text-muted">{alignmentLabel(p.alignment)}</p>
                        <ChecksList checks={p.conditions.checks} />
                        <Link href={`/markets/${p.instrument}`} className="inline-block text-sm text-accent-2 hover:underline">Open chart and full analysis →</Link>
                      </div>
                      <div className="space-y-2">
                        {p.candidates.length === 0
                          ? <p className="text-sm text-muted">No setup matches the rules right now. Waiting is a valid decision.</p>
                          : p.candidates.map((c) => <CandidateCard key={c.setup} c={c} instrument={p.instrument} />)}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </Card>
      )}
    </div>
  );
}
