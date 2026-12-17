"use client";
import { AreaSeries, ColorType, createChart, UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef } from "react";
import { Job, Verdict } from "@/lib/api";
import { Badge } from "./ui";

export const VERDICT: Record<Verdict, { label: string; tone: "up" | "warn" | "down" | "muted"; text: string }> = {
  promising: { label: "Promising", tone: "up", text: "Passed every check on unseen data. Still only a simulation: it must prove itself in paper trading next." },
  weak: { label: "Weak", tone: "warn", text: "Some edge on unseen data, but it failed at least one robustness check. Not good enough to trade." },
  rejected: { label: "Rejected", tone: "down", text: "Lost money on unseen data or in walk-forward testing after costs. Do not trade it." },
  insufficient_trades: { label: "Not enough trades", tone: "muted", text: "Too few trades to judge. Use more history or more pairs." },
};

export function VerdictBadge({ v }: { v: Verdict }) {
  return <Badge tone={VERDICT[v].tone}>{VERDICT[v].label}</Badge>;
}

export function fmtR(x: number | null | undefined) {
  return x === null || x === undefined ? "–" : `${x > 0 ? "+" : ""}${x.toFixed(2)}R`;
}

export function num(x: number | null | undefined, d = 2, suffix = "") {
  return x === null || x === undefined ? "–" : `${x.toFixed(d)}${suffix}`;
}

export function JobProgress({ job, onCancel }: { job: Job; onCancel?: () => void }) {
  const active = job.status === "queued" || job.status === "running";
  return (
    <div className="rounded-xl border border-line bg-panel-2 p-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{job.kind === "backtest" ? "Backtest" : "History download"} #{job.id}</span>
        <Badge tone={job.status === "done" ? "up" : job.status === "failed" ? "down" : job.status === "cancelled" ? "muted" : "accent"}>{job.status}</Badge>
        {active && onCancel && <button onClick={onCancel} className="ml-auto text-xs text-muted underline hover:text-ink">Cancel</button>}
      </div>
      {active && (
        <div className="mt-2 h-2 overflow-hidden rounded-full bg-white/5" role="progressbar" aria-valuenow={job.progress} aria-valuemin={0} aria-valuemax={100}>
          <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${Math.max(2, job.progress)}%` }} />
        </div>
      )}
      <p className="mt-1.5 text-xs text-muted">{job.status === "queued" ? "Waiting to start..." : job.message}{active ? ` · ${job.progress.toFixed(0)}%` : ""}</p>
      {job.error && <p className="mt-1 text-xs text-down">{job.error}</p>}
    </div>
  );
}

export function EquityChart({ points, split }: { points: { time: number; value: number }[]; split?: number }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!box.current || points.length === 0) return;
    const c = createChart(box.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8d8da6", fontSize: 11 },
      grid: { vertLines: { color: "rgba(255,255,255,0.04)" }, horzLines: { color: "rgba(255,255,255,0.04)" } },
      rightPriceScale: { borderColor: "#262638" }, timeScale: { borderColor: "#262638" },
    });
    const s = c.addSeries(AreaSeries, { lineColor: "#a78bfa", topColor: "rgba(139,92,246,0.35)", bottomColor: "rgba(139,92,246,0.02)",
      lineWidth: 2, priceFormat: { type: "price", precision: 0, minMove: 1 } });
    s.setData(points.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
    if (split) {
      const start = points[0].value;
      s.createPriceLine({ price: start, color: "rgba(255,255,255,0.25)", lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: "start" });
    }
    c.timeScale().fitContent();
    return () => c.remove();
  }, [points, split]);
  return <div ref={box} className="h-[260px] w-full" />;
}
