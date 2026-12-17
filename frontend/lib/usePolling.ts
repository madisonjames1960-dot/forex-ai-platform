"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";

// Polls `loader` every `intervalMs` while the tab is visible and keeps the last good data on error.
// Change `key` to restart polling right away (for example when the timeframe changes).
export function usePolling<T>(loader: () => Promise<T>, intervalMs: number, key = "") {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const loaderRef = useRef(loader);

  useEffect(() => {
    loaderRef.current = loader;
  });

  const run = useCallback(async () => {
    try {
      const d = await loaderRef.current();
      setData(d);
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
