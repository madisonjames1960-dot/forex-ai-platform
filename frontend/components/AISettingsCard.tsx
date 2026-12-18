"use client";
import { useState } from "react";
import { AIStatus, api, ApiError } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { Badge, Button, Card, Dot, Skeleton } from "./ui";

export default function AISettingsCard() {
  const s = usePolling(() => api<AIStatus>("/api/ai/status"), 60000, "", "ai-status");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const d = s.data;

  const test = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await api<{ model: string }>("/api/ai/test", { method: "POST" }, 60000);
      setMsg({ ok: true, text: `Connected to ${r.model}.` });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Test failed" });
    } finally {
      setBusy(false);
      s.refresh();
    }
  };

  return (
    <Card title="AI (Google Gemini)">
      {!d ? <Skeleton className="h-16" /> : (
        <div className="space-y-3 text-sm">
          <div className="flex flex-wrap items-center gap-2"><Dot on={d.configured} /><p className="font-medium">Model: {d.model}</p>
            {d.configured ? <Badge tone="up">Key set</Badge> : <Badge tone="warn">Not connected</Badge>}</div>
          <p className="text-muted">Calls today: <span className="num text-ink">{d.usage_today.calls}/{d.usage_today.limit}</span> (your own cap, below the free tier). Errors today: {d.usage_today.errors}.
            {d.usage_today.last_error && <span className="block text-warn">Last error: {d.usage_today.last_error}</span>}</p>
          {!d.configured && <p className="text-muted">Get a free key in Google AI Studio, then add <code className="text-ink">GEMINI_API_KEY</code> on the server (Vercel → forex-ai-api → Settings → Environment Variables). Change the model with <code className="text-ink">GEMINI_MODEL</code> if needed.</p>}
          <Button variant="ghost" onClick={test} disabled={busy || !d.configured}>{busy ? "Testing..." : "Test AI connection"}</Button>
          {msg && <p className={msg.ok ? "text-up" : "text-down"}>{msg.text}</p>}
          <p className="text-xs text-muted">The AI can only block or delay a trade the risk engine has already approved. It never sees your keys and cannot change trades or risk limits.</p>
        </div>
      )}
    </Card>
  );
}
