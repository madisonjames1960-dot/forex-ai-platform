"use client";
import { Badge } from "@/components/ui";
import type { TradeMemory, TradePlan } from "@/lib/api";

const VERDICT: Record<TradePlan["verdict"], { tone: "up" | "warn" | "down"; text: string }> = {
  TRADE: { tone: "up", text: "TRADE" },
  "PRACTICE ONLY": { tone: "warn", text: "PRACTICE ONLY" },
  "NO TRADE": { tone: "down", text: "NO TRADE" },
  "YOUR CHOICE": { tone: "warn", text: "YOUR CHOICE (not proven)" },
};
const LEVEL: Record<string, string> = { high: "High confidence", medium: "Medium confidence", low: "Low confidence" };

/** The structured trade plan: verdict, honest confidence from unseen-data results, levels, evidence and risks. */
export function PlanView({ plan, compact = false }: { plan: TradePlan; compact?: boolean }) {
  const v = VERDICT[plan.verdict] ?? { tone: "warn" as const, text: String(plan.verdict) };
  const c = plan.confidence;
  return (
    <div className="mt-2 rounded-lg border border-line bg-panel-2/60 p-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">Trade plan</span>
        <Badge tone={v.tone}>{v.text}</Badge>
        {c && <Badge tone={c.level === "low" ? "warn" : "accent"}>{LEVEL[c.level]}</Badge>}
        <span className="text-muted">{plan.timeframe} · {plan.strategy_name}</span>
      </div>
      <p className="mt-1 text-muted">{plan.verdict_reason}</p>
      <div className="num mt-1.5 grid grid-cols-2 gap-x-4 gap-y-0.5">
        <span>Entry zone <b>{plan.entry_zone[0]} – {plan.entry_zone[1]}</b></span>
        <span>Reward : risk <b>{plan.reward_to_risk ?? "—"}</b></span>
        <span>Stop <b className="text-down">{plan.stop}</b> ({plan.stop_pips} pips)</span>
        <span>Target <b className="text-up">{plan.target ?? "none"}</b></span>
      </div>
      {c && <p className="mt-1.5">{c.text}</p>}
      {!c && <p className="mt-1.5 text-warn">No results on unseen prices for this pair, so no confidence can be measured.</p>}
      {!compact && (
        <>
          {plan.regime_text && <p className="mt-1 text-muted">Market: {plan.regime_text}</p>}
          {plan.evidence_for.length > 0 && <p className="mt-1 text-up/90">For: {plan.evidence_for.join("; ")}</p>}
          {plan.evidence_against.length > 0 && <p className="mt-1 text-down">Against: {plan.evidence_against.join("; ")}</p>}
          <p className="mt-1 text-muted">Cancel if: {plan.invalidation}</p>
          <p className="mt-1 text-muted">News: {plan.event_risk}</p>
        </>
      )}
      <p className="mt-1 text-[11px] text-muted">{plan.label}</p>
    </div>
  );
}

/** What the market looked like at entry, and how the fill and exit compared with the plan. */
export function MemoryView({ memory, exitQ }: { memory: TradeMemory | null | undefined; exitQ?: { slippage_pips?: number; planned?: number; exit: number; reason: string | null } | null }) {
  if (!memory && !exitQ) return null;
  const slip = (x: number | null | undefined) => x == null ? "—" : `${x > 0 ? "+" : ""}${x} pips ${x > 0 ? "(worse)" : x < 0 ? "(better)" : ""}`;
  return (
    <div className="mt-2 rounded-lg border border-line bg-panel-2/60 p-2.5 text-xs">
      <p className="font-medium">Trade memory</p>
      <div className="num mt-1 grid grid-cols-2 gap-x-4 gap-y-0.5">
        {memory && <span>Expected entry <b>{memory.expected_entry ?? "—"}</b></span>}
        {memory && <span>Actual fill <b>{memory.fill}</b></span>}
        {memory && <span>Entry slippage <b>{slip(memory.slippage_pips)}</b></span>}
        {memory && <span>Spread at entry <b>{memory.spread_pips ?? "—"} pips</b></span>}
        {exitQ?.planned != null && <span>Planned exit <b>{exitQ.planned}</b></span>}
        {exitQ && <span>Actual exit <b>{exitQ.exit}</b></span>}
        {exitQ?.slippage_pips != null && <span>Exit slippage <b>{slip(exitQ.slippage_pips)}</b></span>}
      </div>
      {memory && <p className="mt-1 text-muted">
        {memory.regime_text ?? memory.regime ?? "Market type not recorded"}
        {memory.sessions?.length ? ` · ${memory.sessions.join(", ")} session` : ""}
        {memory.plan_verdict ? ` · plan: ${memory.plan_verdict}` : ""}{memory.confidence ? ` (${memory.confidence} confidence)` : ""}
        {memory.how === "approved" ? " · you approved it" : ""}
      </p>}
    </div>
  );
}
