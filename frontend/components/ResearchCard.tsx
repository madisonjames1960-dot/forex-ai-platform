"use client";
import { useState } from "react";
import { api, ApiError, ResearchReportT } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import { Badge, Button, Card } from "./ui";

export default function ResearchCard() {
  const r = usePolling(() => api<{ reports: ResearchReportT[] }>("/api/research"), 3600000, "", "research");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const latest = r.data?.reports[0];

  const generate = async () => {
    setBusy(true);
    setErr(null);
    try {
      await api("/api/research", { method: "POST" }, 90000);
      r.refresh();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Research report" right={<Button variant="ghost" onClick={generate} disabled={busy}>{busy ? "Working..." : "New report"}</Button>}>
      {err && <p className="mb-2 text-sm text-down">{err}</p>}
      {!latest && <p className="text-sm text-muted">No report yet. Reports look for weak sessions or pairs, paper results drifting from the Lab, and cost problems.</p>}
      {latest && (
        <div className="space-y-3">
          <p className="text-xs text-muted">{new Date(latest.time).toLocaleString()}</p>
          {latest.summary && <p className="rounded-lg border border-accent/30 bg-accent/5 p-3 text-sm text-ink/90">{latest.summary}</p>}
          <ul className="space-y-2">
            {latest.findings.map((f) => (
              <li key={f.title} className="text-sm">
                <div className="flex items-center gap-2"><Badge tone={f.type === "warning" ? "warn" : f.type === "suggestion" ? "accent" : "muted"}>{f.type}</Badge><span className="font-medium">{f.title}</span></div>
                <p className="mt-0.5 text-muted">{f.detail}</p>
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted">Findings are calculated from your data by code; the AI only words the summary. Nothing changes automatically: any new strategy version must pass the Strategy Lab first.</p>
        </div>
      )}
    </Card>
  );
}
