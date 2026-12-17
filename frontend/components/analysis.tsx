// Shared pieces for showing analysis results.
import { Candidate, Check, Conditions, decimals } from "@/lib/api";
import { Badge } from "./ui";

export function BiasBadge({ bias }: { bias?: string | null }) {
  if (bias === "bullish") return <Badge tone="up">Bullish</Badge>;
  if (bias === "bearish") return <Badge tone="down">Bearish</Badge>;
  if (bias === "neutral") return <Badge>Neutral</Badge>;
  return <Badge tone="warn">No data</Badge>;
}

export function StatusBadge({ status }: { status: Conditions["status"] }) {
  if (status === "suitable") return <Badge tone="up">Suitable</Badge>;
  if (status === "caution") return <Badge tone="warn">Caution</Badge>;
  return <Badge tone="down">Stand aside</Badge>;
}

export function alignmentLabel(a: string) {
  return ({
    aligned_bullish: "All timeframes bullish", aligned_bearish: "All timeframes bearish",
    higher_tf_bullish: "Daily + 4h bullish", higher_tf_bearish: "Daily + 4h bearish",
    mixed: "Mixed", insufficient_data: "Not enough data",
  } as Record<string, string>)[a] ?? a;
}

const ICON = { pass: "✓", warn: "!", fail: "✕" };
const TONE = { pass: "text-up", warn: "text-warn", fail: "text-down" };

export function ChecksList({ checks }: { checks: Check[] }) {
  return (
    <ul className="space-y-1.5 text-sm">
      {checks.map((c) => (
        <li key={c.name} className="flex gap-2">
          <span className={`w-4 shrink-0 text-center font-bold ${TONE[c.status]}`} aria-label={c.status}>{ICON[c.status]}</span>
          <span><span className="text-ink">{c.name}:</span> <span className="text-muted">{c.detail}</span></span>
        </li>
      ))}
    </ul>
  );
}

export function CandidateCard({ c, instrument }: { c: Candidate; instrument: string }) {
  return (
    <div className="rounded-xl border border-line bg-panel-2 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={c.direction === "buy" ? "up" : "down"}>{c.direction.toUpperCase()}</Badge>
        <p className="font-medium">{c.setup}</p>
        <span className="text-xs text-muted">{c.timeframe}</span>
        <span className="ml-auto"><Badge tone="warn">Untested idea</Badge></span>
      </div>
      <ul className="mt-2 list-disc space-y-0.5 pl-5 text-sm text-ink/90">{c.evidence.map((e) => <li key={e}>{e}</li>)}</ul>
      {c.against.length > 0 && (
        <div className="mt-2 text-sm"><p className="text-xs text-muted">Against:</p>
          <ul className="list-disc pl-5 text-warn/90">{c.against.map((e) => <li key={e}>{e}</li>)}</ul></div>
      )}
      <p className="num mt-2 text-xs text-muted">Invalidation {c.invalidation.toFixed(decimals(instrument))} ({c.risk_pips} pips away). {c.invalidation_note}</p>
    </div>
  );
}
