"use client";
import { useState } from "react";
import { CONTROLS_EVENT } from "@/components/Controls";
import { Button } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

const input = "w-full rounded-lg border border-line bg-bg px-3 py-2 text-sm text-ink";

/** The user's own switch: let real money trade a Lab-passed strategy before its edge is statistically proven. */
export default function RealUnproven() {
  const s = usePolling(() => api<{ real_unproven?: boolean }>("/api/system/status"), 30000, "", "status-unproven");
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [confirmText, setConfirmText] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const on = !!s.data?.real_unproven;
  const send = async (turnOn: boolean) => {
    setBusy(true); setMsg(null);
    try {
      await api("/api/system/real-unproven", { method: "POST", body: JSON.stringify({ on: turnOn, password, confirm_text: confirmText }) });
      setMsg({ ok: true, text: turnOn ? "On: real money may trade before the edge is proven." : "Off: real money waits for a proven edge again." });
      setOpen(false); setPassword(""); setConfirmText("");
      window.dispatchEvent(new Event(CONTROLS_EVENT));
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Request failed" });
    } finally { setBusy(false); s.refresh(); }
  };
  return (
    <div className="mt-2 space-y-2 border-t border-warn/20 pt-2">
      <p className="font-medium">Real money before the edge is proven: {on ? <span className="text-warn">on</span> : "off"}</p>
      <p className="text-xs text-muted">
        Normally real money only trades when the trade plan says TRADE: the strategy&apos;s edge holds on unseen prices even with a cautious
        estimate. Switch this on to also allow real money when the Lab passed the strategy but it has too few unseen trades to prove it
        (plan says PRACTICE ONLY). A strategy with no unseen-data results is still never traded with real money. All other locks stay:
        your demo record, risk limits and the emergency stop.
      </p>
      {on ? <Button variant="ghost" disabled={busy} onClick={() => send(false)}>Turn off</Button>
        : !open ? <button onClick={() => setOpen(true)} className="text-xs text-warn underline">Turn on</button> : (
        <form onSubmit={(e) => { e.preventDefault(); send(true); }} className="space-y-2">
          <p className="text-xs text-ink/80">You accept a higher chance of losing money: an unproven edge may be luck. You stay responsible for every trade.</p>
          <label className="block text-xs text-muted">Your password
            <input className={`${input} mt-1`} type="password" required value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
          </label>
          <label className="block text-xs text-muted">Type MY RISK to confirm
            <input className={`${input} mt-1`} required value={confirmText} onChange={(e) => setConfirmText(e.target.value)} autoComplete="off" />
          </label>
          <div className="flex gap-2">
            <Button type="submit" disabled={busy}>Turn on</Button>
            <Button type="button" variant="ghost" disabled={busy} onClick={() => setOpen(false)}>Cancel</Button>
          </div>
        </form>
      )}
      {msg && <p className={`text-xs ${msg.ok ? "text-up" : "text-down"}`}>{msg.text}</p>}
    </div>
  );
}
