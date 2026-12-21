"use client";
import {
  CandlestickSeries, ColorType, createChart, createSeriesMarkers, IChartApi, IPriceLine, ISeriesApi, ISeriesMarkersPluginApi,
  LineSeries, LineStyle, Time, UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { CandleBar, decimals, PriceLevel, StrategyMarker, Zone } from "@/lib/api";

// EMA for display only (same formula as the backend: seeded with the first n-bar average).
function emaPoints(bars: CandleBar[], n: number) {
  if (bars.length < n) return [];
  const k = 2 / (n + 1);
  let prev = bars.slice(0, n).reduce((s, b) => s + b.close, 0) / n;
  const out = [{ time: bars[n - 1].time as UTCTimestamp, value: prev }];
  for (let i = n; i < bars.length; i++) {
    prev = bars[i].close * k + prev * (1 - k);
    out.push({ time: bars[i].time as UTCTimestamp, value: prev });
  }
  return out;
}

export default function CandleChart({ bars, instrument, showEma = true, zones = [], markers = [], levels = [], heightClass = "h-[360px] sm:h-[460px]" }: {
  bars: CandleBar[]; instrument: string; showEma?: boolean; zones?: Zone[]; markers?: StrategyMarker[]; levels?: PriceLevel[]; heightClass?: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const e20 = useRef<ISeriesApi<"Line"> | null>(null);
  const e50 = useRef<ISeriesApi<"Line"> | null>(null);
  const lines = useRef<IPriceLine[]>([]);
  const marks = useRef<ISeriesMarkersPluginApi<Time> | null>(null);

  useEffect(() => {
    if (!box.current) return;
    const c = createChart(box.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8d8da6", fontSize: 11 },
      grid: { vertLines: { color: "rgba(255,255,255,0.04)" }, horzLines: { color: "rgba(255,255,255,0.04)" } },
      rightPriceScale: { borderColor: "#262638" },
      timeScale: { borderColor: "#262638", timeVisible: true, secondsVisible: false },
      crosshair: { vertLine: { color: "#8b5cf6", labelBackgroundColor: "#8b5cf6" }, horzLine: { color: "#8b5cf6", labelBackgroundColor: "#8b5cf6" } },
    });
    const d = decimals(instrument);
    candles.current = c.addSeries(CandlestickSeries, {
      upColor: "#22c55e", downColor: "#ef4444", borderVisible: false, wickUpColor: "#22c55e", wickDownColor: "#ef4444",
      priceFormat: { type: "price", precision: d, minMove: 1 / 10 ** d },
    });
    const lineOpts = { lineWidth: 1 as const, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    e20.current = c.addSeries(LineSeries, { ...lineOpts, color: "#a78bfa" });
    e50.current = c.addSeries(LineSeries, { ...lineOpts, color: "#38bdf8" });
    marks.current = createSeriesMarkers(candles.current, []);
    chart.current = c;
    return () => {
      c.remove();
      chart.current = candles.current = e20.current = e50.current = null;
      marks.current = null;
      lines.current = [];
    };
  }, [instrument]);

  useEffect(() => {
    candles.current?.setData(bars.map((b) => ({ time: b.time as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close })));
    e20.current?.setData(showEma ? emaPoints(bars, 20) : []);
    e50.current?.setData(showEma ? emaPoints(bars, 50) : []);
  }, [bars, showEma]);

  useEffect(() => {
    const s = candles.current;
    if (!s) return;
    lines.current.forEach((l) => s.removePriceLine(l));
    lines.current = zones.map((z) => s.createPriceLine({
      price: z.mid, color: "rgba(245,158,11,0.55)", lineWidth: 1, lineStyle: LineStyle.Dashed,
      axisLabelVisible: false, title: `S/R ×${z.touches}`,
    })).concat(levels.map((v) => s.createPriceLine({
      price: v.price, color: v.color, lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true, title: v.title,
    })));
  }, [zones, levels, bars]);

  // Strategy markers: an arrow on each candle where the strategy's rules were met when it closed.
  // Only markers inside the shown candles are drawn (other timeframes would put them on the wrong bar).
  useEffect(() => {
    if (!marks.current) return;
    const times = new Set(bars.map((b) => b.time));
    marks.current.setMarkers(markers.filter((m) => times.has(m.time)).map((m) => ({
      time: m.time as UTCTimestamp,
      position: m.direction === 1 ? "belowBar" as const : "aboveBar" as const,
      shape: m.direction === 1 ? "arrowUp" as const : "arrowDown" as const,
      color: m.direction === 1 ? "#22c55e" : "#ef4444",
      text: m.entry != null ? (m.direction === 1 ? "Buy limit" : "Sell limit") : m.direction === 1 ? "Buy" : "Sell",
    })));
  }, [markers, bars]);

  return <div ref={box} className={`w-full ${heightClass}`} />;
}
