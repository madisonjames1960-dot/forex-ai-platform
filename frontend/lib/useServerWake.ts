"use client";
import { useEffect, useState } from "react";

export type WakeState = { ready: boolean; seconds: number; failed: boolean };

// Pings the public health check until the server answers, so it is awake by the time you sign in.
// The server sleeps when nobody uses it; the first answer after that can take a little while.
export function useServerWake(): WakeState {
  const [state, setState] = useState<WakeState>({ ready: false, seconds: 0, failed: false });

  useEffect(() => {
    let stopped = false;
    const started = Date.now();
    const clock = setInterval(() => {
      if (!stopped) setState((s) => (s.ready ? s : { ...s, seconds: Math.round((Date.now() - started) / 1000) }));
    }, 1000);

    const ping = async () => {
      while (!stopped) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 60000);
        try {
          const r = await fetch("/api/health", { cache: "no-store", signal: controller.signal });
          if (r.ok) {
            setState({ ready: true, seconds: Math.round((Date.now() - started) / 1000), failed: false });
            return;
          }
        } catch {
          /* still waking or offline: try again below */
        } finally {
          clearTimeout(timer);
        }
        if (Date.now() - started > 120000) {
          setState((s) => ({ ...s, failed: true }));
          return;
        }
        await new Promise((r) => setTimeout(r, 3000));
      }
    };
    ping();
    return () => {
      stopped = true;
      clearInterval(clock);
    };
  }, []);

  return state;
}
