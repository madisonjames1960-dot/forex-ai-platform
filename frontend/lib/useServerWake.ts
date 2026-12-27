"use client";
import { useEffect, useState } from "react";

// down: the server answered but says Forex AI can't work right now (its database is unavailable). The site shows
// a clear "back soon" screen and checks again every minute, instead of loading forever.
export type WakeState = { ready: boolean; seconds: number; slow: boolean; failed: boolean; down: boolean };

// Forex AI's back end rests when nobody uses it, and the first answer after that can take up to a minute or two.
// One shared check for the whole app: it asks /api/health until a real answer comes back. Anything that isn't
// Forex AI's own JSON answer (a timeout, an error page, a holding page) counts as "still getting ready".
const SLOW_AFTER = 45_000; // say "almost there" after this
const GIVE_UP_AFTER = 300_000; // stop and offer a reload after 5 minutes
const DOWN_RECHECK = 60_000; // while it says it is down, look again this often

type Listener = (s: WakeState) => void;
let current: WakeState = { ready: false, seconds: 0, slow: false, failed: false, down: false };
let running = false;
let startedAt = 0;
const listeners = new Set<Listener>();

function publish(next: WakeState) {
  current = next;
  listeners.forEach((l) => l(current));
}

type Health = "ok" | "down" | "no";

async function check(): Promise<Health> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30_000);
  try {
    const r = await fetch("/api/health", { cache: "no-store", signal: controller.signal, headers: { Accept: "application/json" } });
    if (!r.ok || !(r.headers.get("content-type") || "").includes("application/json")) return "no";
    const body = (await r.json()) as { status?: string };
    if (body?.status === "ok") return "ok";
    return body?.status === "unavailable" ? "down" : "no";
  } catch {
    return "no";
  } finally {
    clearTimeout(timer);
  }
}

function start() {
  if (running || current.ready) return;
  running = true;
  startedAt = Date.now();
  publish({ ready: false, seconds: 0, slow: false, failed: false, down: false });
  const clock = setInterval(() => {
    if (current.ready || current.failed) return clearInterval(clock);
    if (current.down) return;
    const ms = Date.now() - startedAt;
    publish({ ...current, seconds: Math.round(ms / 1000), slow: ms > SLOW_AFTER });
  }, 1000);
  (async () => {
    while (true) {
      const h = await check();
      if (h === "ok") {
        publish({ ready: true, seconds: Math.round((Date.now() - startedAt) / 1000), slow: false, failed: false, down: false });
        break;
      }
      if (h === "down") {
        if (!current.down) publish({ ...current, down: true, slow: false });
        await new Promise((r) => setTimeout(r, DOWN_RECHECK));
        continue;
      }
      if (Date.now() - startedAt > GIVE_UP_AFTER) {
        publish({ ...current, failed: true });
        break;
      }
      await new Promise((r) => setTimeout(r, 2500));
    }
    running = false;
    clearInterval(clock);
  })();
}

// The back end stopped answering after it was ready (it may have gone back to sleep): check again from scratch.
export function isDown() {
  return current.down;
}

export function markNotReady() {
  if (current.ready || current.failed) {
    publish({ ready: false, seconds: 0, slow: false, failed: false, down: false });
    start();
  }
}

// Resolves true once the back end answers (starting the check if needed), false if it gives up or maxMs passes.
export function waitForWake(maxMs = 240_000): Promise<boolean> {
  if (current.ready) return Promise.resolve(true);
  start();
  if (current.down) return Promise.resolve(false);
  return new Promise((resolve) => {
    const done = (ok: boolean) => {
      listeners.delete(listen);
      clearTimeout(timer);
      resolve(ok);
    };
    const listen: Listener = (st) => {
      if (st.ready) done(true);
      else if (st.failed || st.down) done(false);
    };
    const timer = setTimeout(() => done(current.ready), maxMs);
    listeners.add(listen);
  });
}

// Try again after "failed" (the Reload button uses a full page load instead).
export function retryWake() {
  if (!current.ready) {
    current = { ready: false, seconds: 0, slow: false, failed: false, down: false };
    start();
  }
}

export function useServerWake(): WakeState {
  const [state, setState] = useState<WakeState>(current);
  useEffect(() => {
    listeners.add(setState);
    queueMicrotask(() => setState(current));
    start();
    return () => {
      listeners.delete(setState);
    };
  }, []);
  return state;
}
