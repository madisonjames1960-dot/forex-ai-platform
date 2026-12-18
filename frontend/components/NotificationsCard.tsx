"use client";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { currentSubscription, isIOS, isStandalone, pushSupported, subscribePush } from "@/lib/pwa";
import { usePolling } from "@/lib/usePolling";
import { Badge, Button, Card, Dot, ErrorNote, Skeleton } from "./ui";

type Kind = "trade_opened" | "trade_closed" | "risk_alerts" | "ai_vetoes";
type PushConfig = {
  configured: boolean; public_key: string | null; devices: number; settings: Record<Kind, boolean>;
  recent: { title: string; body: string; kind: string; delivered: number; time: string }[];
};

const KINDS: { key: Kind; label: string; hint: string }[] = [
  { key: "trade_opened", label: "Trade opened", hint: "A strategy opened a paper or practice trade." },
  { key: "trade_closed", label: "Trade closed", hint: "Stop, target, time exit or manual close, with the result." },
  { key: "risk_alerts", label: "Risk and system alerts", hint: "Loss limit hit, emergency stop, broker error, reconciliation problem." },
  { key: "ai_vetoes", label: "AI vetoes", hint: "The AI reviewer blocked a trade the risk engine approved." },
];

export default function NotificationsCard() {
  const cfg = usePolling(() => api<PushConfig>("/api/push/config"), 60000, "", "push-config");
  const [device, setDevice] = useState<"checking" | "unsupported" | "ios_install" | "off" | "on" | "blocked">("checking");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const c = cfg.data;

  useEffect(() => {
    let cancelled = false;
    (async () => {
      let state: typeof device;
      if (!pushSupported()) state = isIOS() && !isStandalone() ? "ios_install" : "unsupported";
      else if (Notification.permission === "denied") state = "blocked";
      else state = (await currentSubscription()) ? "on" : "off";
      if (!cancelled) setDevice(state);
    })();
    return () => { cancelled = true; };
  }, []);

  const run = async (fn: () => Promise<string>) => {
    setBusy(true);
    setMsg(null);
    try {
      setMsg({ ok: true, text: await fn() });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError || e instanceof Error ? e.message : "Something went wrong." });
    } finally {
      setBusy(false);
      cfg.refresh();
    }
  };

  const turnOn = () => run(async () => {
    if (!c?.public_key) throw new Error("Alerts are not set up on the server yet.");
    const sub = await subscribePush(c.public_key);
    const json = sub.toJSON();
    await api("/api/push/subscribe", { method: "POST", body: JSON.stringify({ endpoint: json.endpoint, keys: json.keys }) });
    setDevice("on");
    return "Alerts are on for this device.";
  });

  const turnOff = () => run(async () => {
    const sub = await currentSubscription();
    if (sub) {
      await api("/api/push/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint: sub.endpoint }) });
      await sub.unsubscribe();
    }
    setDevice("off");
    return "Alerts are off for this device.";
  });

  const toggle = (k: Kind) => run(async () => {
    if (!c) throw new Error("Settings not loaded yet.");
    await api("/api/push/settings", { method: "PUT", body: JSON.stringify({ ...c.settings, [k]: !c.settings[k] }) });
    return `${KINDS.find((x) => x.key === k)?.label} alerts ${c.settings[k] ? "off" : "on"}.`;
  });

  const test = () => run(async () => {
    const r = await api<{ delivered: number }>("/api/push/test", { method: "POST" });
    if (!r.delivered) throw new Error("The test alert could not be delivered to any device. Turn alerts off and on again on this device.");
    return `Test alert sent to ${r.delivered} device${r.delivered === 1 ? "" : "s"}. It should appear in a few seconds.`;
  });

  return (
    <Card title="Notifications">
      {cfg.error && <ErrorNote error={cfg.error} />}
      {!c && !cfg.error && <Skeleton className="h-24" />}
      {c && (
        <div className="space-y-4 text-sm">
          {!c.configured ? (
            <p className="rounded-xl border border-warn/30 bg-warn/10 p-3 text-warn">
              Phone alerts are not set up on the server yet (VAPID keys missing). They are added in the backend&apos;s Vercel settings.
            </p>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Dot on={device === "on"} />
                <p className="font-medium">This device</p>
                {device === "on" && <Badge tone="up">Alerts on</Badge>}
                {device === "off" && <Badge>Alerts off</Badge>}
                {device === "blocked" && <Badge tone="warn">Blocked</Badge>}
                <span className="ml-auto text-xs text-muted">{c.devices} device{c.devices === 1 ? "" : "s"} signed up</span>
              </div>
              {device === "ios_install" && <p className="text-muted">On iPhone, alerts work only in the installed app. Tap Share, then Add to Home Screen, open Forex AI from your Home Screen and come back here.</p>}
              {device === "unsupported" && <p className="text-muted">This browser can&apos;t receive alerts. Use Chrome on Android or a computer, or the installed app on iPhone.</p>}
              {device === "blocked" && <p className="text-muted">Notifications are blocked for this site. Allow them in your browser or phone settings, then reload this page.</p>}
              <div className="flex flex-wrap gap-2">
                {device === "off" && <Button disabled={busy} onClick={turnOn}>Turn on alerts on this device</Button>}
                {device === "on" && <Button variant="ghost" disabled={busy} onClick={turnOff}>Turn off on this device</Button>}
                <Button variant="ghost" disabled={busy || c.devices === 0} onClick={test}>Send test alert</Button>
              </div>

              <div className="divide-y divide-line/60 rounded-xl border border-line">
                {KINDS.map((k) => (
                  <label key={k.key} className="flex cursor-pointer items-center gap-3 px-3 py-2.5">
                    <input type="checkbox" className="h-4 w-4 accent-accent" checked={c.settings[k.key]} disabled={busy} onChange={() => toggle(k.key)} />
                    <span className="flex-1"><span className="block">{k.label}</span><span className="block text-xs text-muted">{k.hint}</span></span>
                  </label>
                ))}
              </div>
            </>
          )}
          {msg && <p className={msg.ok ? "text-up" : "text-down"}>{msg.text}</p>}

          <div>
            <p className="mb-1 text-xs font-medium tracking-wide text-muted uppercase">Recent alerts</p>
            {c.recent.length === 0 ? <p className="text-muted">No alerts sent yet.</p> : (
              <ul className="divide-y divide-line/60">
                {c.recent.map((r, i) => (
                  <li key={r.time + i} className="py-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium">{r.title}</span>
                      <span className="text-xs text-muted">{new Date(r.time).toLocaleString()}</span>
                    </div>
                    <p className="text-muted">{r.body}</p>
                    <p className="text-xs text-muted">{r.delivered > 0 ? `Delivered to ${r.delivered} device${r.delivered === 1 ? "" : "s"}` : "Not delivered to any device"}</p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}
