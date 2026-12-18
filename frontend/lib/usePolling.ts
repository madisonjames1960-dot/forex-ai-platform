"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, screenCache } from "./api";

// Polls `loader` every `intervalMs` while the tab is visible and keeps the last good data on error.
// Change `key` to restart polling right away (for example when the timeframe changes).
// `cacheName` (optional): show this screen's last real answer at once when you come back to it,
// while a fresh one loads.
export function usePolling<T>(loader: () => Promise<T>, intervalMs: number, key = "", cacheName?: string) {
  const slot = cacheName ? `${cacheName}|${key}` : null;
  const [data, setData] = useState<T | null>(() => (slot ? screenCache.get<T>(slot) ?? null : null));
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(() => !(slot && screenCache.get(slot) !== undefined));
  const loaderRef = useRef(loader);
  const slotRef = useRef(slot);

  useEffect(() => {
    loaderRef.current = loader;
    slotRef.current = slot;
  });

  const run = useCallback(async () => {
    const mySlot = slotRef.current; // remember which screen asked, in case it changes while we wait
    try {
      const d = await loaderRef.current();
      setData(d);
      if (mySlot) screenCache.set(mySlot, d);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "Unexpected error"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    let stopped = false;
    const tick = async () => {
      if (!document.hidden) await run();
      if (!stopped) timer = setTimeout(tick, intervalMs);
    };
    tick();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [run, intervalMs, key]);

  return { data, error, loading, refresh: run };
}
