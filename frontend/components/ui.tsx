import Link from "next/link";
import { ApiError } from "@/lib/api";

export function Card({ title, children, right, className = "" }: {
  title?: string; children: React.ReactNode; right?: React.ReactNode; className?: string;
}) {
  return (
    <section className={`rounded-2xl border border-line bg-panel p-4 sm:p-5 ${className}`}>
      {(title || right) && (
        <div className="mb-3 flex items-center justify-between gap-3">
          {title && <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">{title}</h2>}
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

export function Badge({ tone = "muted", children }: { tone?: "up" | "down" | "warn" | "accent" | "muted"; children: React.ReactNode }) {
  const tones = {
    up: "bg-up/15 text-up border-up/30",
    down: "bg-down/15 text-down border-down/30",
    warn: "bg-warn/15 text-warn border-warn/30",
    accent: "bg-accent/15 text-accent-2 border-accent/30",
    muted: "bg-white/5 text-muted border-line",
  };
  return <span className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>{children}</span>;
}

export function Dot({ on }: { on: boolean }) {
  return <span className={`inline-block h-2 w-2 rounded-full ${on ? "bg-up shadow-[0_0_8px] shadow-up" : "bg-muted/40"}`} />;
}

export function Button({ children, variant = "primary", className = "", ...props }:
  React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "ghost" }) {
  const base = "inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-medium transition disabled:opacity-50 disabled:cursor-not-allowed";
  const v = variant === "primary"
    ? "bg-accent text-white hover:bg-accent-2 focus-visible:outline-2 focus-visible:outline-accent-2"
    : "border border-line text-ink hover:bg-white/5";
  return <button className={`${base} ${v} ${className}`} {...props}>{children}</button>;
}

// Shows a clear message for an API error. Provider-not-connected gets a pointer to Settings.
export function ErrorNote({ error }: { error: ApiError }) {
  const notConnected = error.code === "provider_not_configured";
  return (
    <div className={`rounded-xl border p-3 text-sm ${notConnected ? "border-warn/30 bg-warn/10 text-warn" : "border-down/30 bg-down/10 text-down"}`}>
      <p>{error.message}</p>
      {notConnected && <p className="mt-1 text-ink/80">No prices are shown until a real data provider is connected. See <Link className="underline" href="/settings">Settings</Link>.</p>}
    </div>
  );
}

export function Skeleton({ className = "" }: { className?: string }) {
  return <div className={`animate-pulse rounded-lg bg-white/5 ${className}`} />;
}
