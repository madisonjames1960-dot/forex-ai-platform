"use client";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";

// On the free serverless host nothing runs in the background between requests. While this page is open and
// a Lab job is queued or running, ask the server to keep working on it: one request at a time, then a short pause.
export function useJobDriver(hasActiveJobs: boolean, onSlice: () => void) {
  const [working, setWorking] = useState(false);
  const active = useRef(hasActiveJobs);
  const slice = useRef(onSlice);
  useEffect(() => {
    active.current = hasActiveJobs;
    slice.current = onSlice;
  });

  useEffect(() => {
    if (!hasActiveJobs) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const loop = async () => {
      if (stopped) return;
      if (active.current && !document.hidden) {
        setWorking(true);
        try {
          await api("/api/jobs/work", { method: "POST" }, 90000);
        } catch {
          /* the job's own status shows any problem; try again after the pause */
        } finally {
          setWorking(false);
          slice.current();
        }
      }
      if (!stopped && active.current) timer = setTimeout(loop, 5000);
    };
    loop();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [hasActiveJobs]);

  return working;
}
