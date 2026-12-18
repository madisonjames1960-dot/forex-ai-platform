"use client";
import { useState } from "react";
import { Logo } from "./AppShell";
import { Button } from "./ui";

export type Field = { name: string; label: string; type?: string; autoComplete?: string; hint?: string; minLength?: number };

export default function AuthForm({ title, subtitle, fields, submitLabel, onSubmit, footer, notice, done }: {
  title: string; subtitle: string; fields: Field[]; submitLabel: string;
  onSubmit: (values: Record<string, string>) => Promise<void>; footer?: React.ReactNode; notice?: React.ReactNode;
  done?: React.ReactNode; // shown in place of the form once it has worked
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit(values);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid min-h-screen place-items-center bg-[radial-gradient(ellipse_at_top,rgba(139,92,246,0.18),transparent_60%)] p-4">
      <form onSubmit={submit} className="w-full max-w-sm rounded-2xl border border-line bg-panel p-6 shadow-2xl shadow-black/40">
        <Logo />
        <h1 className="mt-6 text-xl font-semibold">{title}</h1>
        <p className="mt-1 text-sm text-muted">{subtitle}</p>
        {notice && <div className="mt-3">{notice}</div>}
        {done ? <div role="status" className="mt-6 rounded-xl border border-up/30 bg-up/10 p-3 text-sm text-ink">{done}</div> : <>
        <div className="mt-6 space-y-4">
          {fields.map((f) => (
            <label key={f.name} className="block">
              <span className="text-sm text-ink/90">{f.label}</span>
              <input
                required type={f.type || "text"} autoComplete={f.autoComplete} minLength={f.minLength}
                value={values[f.name] || ""}
                onChange={(e) => setValues((v) => ({ ...v, [f.name]: e.target.value }))}
                className="mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2.5 text-sm outline-none focus:border-accent"
              />
              {f.hint && <span className="mt-1 block text-xs text-muted">{f.hint}</span>}
            </label>
          ))}
        </div>
        {error && <p role="alert" className="mt-4 rounded-lg border border-down/30 bg-down/10 p-2.5 text-sm text-down">{error}</p>}
        <Button type="submit" disabled={busy} className="mt-6 w-full">{busy ? "Please wait..." : submitLabel}</Button>
        </>}
        {footer && <div className="mt-4 text-center text-xs text-muted">{footer}</div>}
      </form>
    </div>
  );
}
