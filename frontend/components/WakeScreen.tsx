"use client";
import { useEffect, useState } from "react";
import type { WakeState } from "@/lib/useServerWake";

// The full-screen Forex AI loading screen shown while the back end starts up. Branded, no hosting details.
const TIPS = [
  "Every trade passes independent risk checks before it is placed.",
  "Paper and demo money let you test a method before any real money is used.",
  "The Lab tests trading methods on years of real price history.",
  "You can stop all new trades at any time from the controls bar.",
  "Signals mode shows ideas you can place yourself, with entry, stop and target.",
];

// Fake but honest progress: moves quickly at first, then slows, and only reaches 100% when the answer comes.
function progressFor(seconds: number, ready: boolean) {
  if (ready) return 100;
  return Math.min(94, Math.round(94 * (1 - Math.exp(-seconds / 25))));
}

export default function WakeScreen({ wake }: { wake: WakeState }) {
  const [tip, setTip] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setTip((i) => (i + 1) % TIPS.length), 6000);
    return () => clearInterval(t);
  }, []);
  const pct = progressFor(wake.seconds, wake.ready);
  if (wake.down) return <DownScreen />;

  return (
    <div className="grid min-h-screen place-items-center bg-[radial-gradient(ellipse_at_top,rgba(139,92,246,0.22),transparent_60%)] p-6 text-center">
      <div className="w-full max-w-sm">
        <div className="relative mx-auto h-20 w-20">
          <div className="absolute inset-0 animate-ping rounded-2xl bg-accent/20" />
          <div className="relative grid h-20 w-20 place-items-center rounded-2xl bg-gradient-to-br from-accent to-indigo-500 text-2xl font-bold text-white shadow-lg shadow-accent/30">FX</div>
        </div>
        <div className="mx-auto mt-6 flex h-10 items-end justify-center gap-1.5" aria-hidden>
          {[0.5, 0.8, 0.4, 1, 0.65, 0.9, 0.55].map((h, i) => (
            <span key={i} className="w-2 animate-pulse rounded-sm bg-accent-2/70"
              style={{ height: `${h * 100}%`, animationDelay: `${i * 0.15}s` }} />
          ))}
        </div>
        <h1 className="mt-6 text-lg font-semibold">
          {wake.failed ? "Forex AI isn't answering" : wake.slow ? "Almost ready..." : "Getting Forex AI ready..."}
        </h1>
        {wake.failed ? (
          <>
            <p className="mt-2 text-sm text-muted">Check your internet connection, then try again.</p>
            <button onClick={() => window.location.reload()}
              className="mt-5 rounded-xl bg-accent px-6 py-2.5 text-sm font-medium text-white hover:bg-accent-2">Try again</button>
          </>
        ) : (
          <>
            <p className="mt-2 text-sm text-muted">Loading prices, your account and your settings. This can take up to a minute.</p>
            <div className="mt-5 h-1.5 w-full overflow-hidden rounded-full bg-line" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
              <div className="h-full rounded-full bg-gradient-to-r from-accent to-indigo-400 transition-all duration-1000" style={{ width: `${pct}%` }} />
            </div>
            <p className="mt-2 text-xs text-muted">{pct}%</p>
            <p key={tip} className="mt-6 min-h-10 text-xs text-muted/90">{TIPS[tip]}</p>
          </>
        )}
      </div>
    </div>
  );
}

// Shown when Forex AI answers but can't work right now. Calm, clear, and it checks again by itself every minute.
export function DownScreen() {
  return (
    <div className="grid min-h-screen place-items-center bg-[radial-gradient(ellipse_at_top,rgba(139,92,246,0.22),transparent_60%)] p-6 text-center">
      <div className="w-full max-w-sm" role="status" aria-live="polite">
        <div className="mx-auto grid h-20 w-20 place-items-center rounded-2xl bg-gradient-to-br from-accent to-indigo-500 text-2xl font-bold text-white shadow-lg shadow-accent/30">FX</div>
        <h1 className="mt-6 text-lg font-semibold">Forex AI is down for maintenance</h1>
        <p className="mt-2 text-sm text-muted">We&apos;ll be back soon. Your account, settings and trade history are safe.</p>
        <p className="mt-4 text-xs text-muted">This page checks again by itself every minute and opens Forex AI as soon as it&apos;s back.</p>
        <button onClick={() => window.location.reload()}
          className="mt-5 rounded-xl border border-line px-6 py-2.5 text-sm font-medium hover:bg-white/5">Check now</button>
      </div>
    </div>
  );
}
