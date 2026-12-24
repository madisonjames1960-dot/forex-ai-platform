"use client";
import { useEffect, useState } from "react";
import { Badge, Button, Card, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";
import AutoRunCard from "@/components/AutoRunCard";

type AdminUser = {
  id: number; name: string; email: string; role: string; active: boolean; email_verified: boolean;
  created_at: string | null; last_login_at: string | null; mode: string; broker: string; open_positions: number;
};
type Platform = { signups_open: boolean; ai_user_daily_limit: number; max_users: number; email_ready: boolean; users: number };

const day = (d: string | null) => (d ? new Date(d).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "Never");

export default function AdminPage() {
  const users = usePolling(() => api<{ users: AdminUser[] }>("/api/admin/users"), 60000, "", "admin-users");
  const platform = usePolling(() => api<Platform>("/api/admin/platform"), 60000, "", "admin-platform");
  const [form, setForm] = useState<Platform | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    if (platform.data && !form) queueMicrotask(() => setForm(platform.data));
  }, [platform.data, form]);

  const act = async (key: string, fn: () => Promise<unknown>) => {
    setBusy(key);
    setError(null);
    try {
      await fn();
      users.refresh();
      platform.refresh();
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "Something went wrong"));
    } finally {
      setBusy(null);
    }
  };

  const save = () => form && act("save", async () => {
    const r = await api<Platform>("/api/admin/platform", { method: "PUT", body: JSON.stringify({
      signups_open: form.signups_open, ai_user_daily_limit: form.ai_user_daily_limit, max_users: form.max_users }) });
    setForm(r);
    setSaved(true);
    setTimeout(() => setSaved(false), 2500);
  });

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Admin</h1>
        <p className="text-sm text-muted">Who uses the platform, and who can join. Only you see this page.</p>
      </div>
      {(error || users.error || platform.error) && <ErrorNote error={(error || users.error || platform.error)!} />}

      <AutoRunCard />

      <Card title="Sign-ups">
        {!form ? <Skeleton className="h-24" /> : (
          <div className="space-y-4 text-sm">
            <label className="flex items-center gap-3">
              <input type="checkbox" checked={form.signups_open} onChange={(e) => setForm({ ...form, signups_open: e.target.checked })} />
              <span>Let new people create accounts</span>
            </label>
            <div className="grid gap-4 sm:grid-cols-2">
              <label className="block">
                <span className="text-muted">Most accounts allowed</span>
                <input type="number" min={1} value={form.max_users} onChange={(e) => setForm({ ...form, max_users: Number(e.target.value) })}
                  className="mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2 outline-none focus:border-accent" />
              </label>
              <label className="block">
                <span className="text-muted">AI questions per user per day</span>
                <input type="number" min={0} value={form.ai_user_daily_limit} onChange={(e) => setForm({ ...form, ai_user_daily_limit: Number(e.target.value) })}
                  className="mt-1 w-full rounded-xl border border-line bg-bg px-3 py-2 outline-none focus:border-accent" />
              </label>
            </div>
            <p className="text-muted">
              {form.email_ready
                ? "Emails are on: new people confirm their own email."
                : "Emails are off: new people wait for you to approve them below, and password reset is not offered."}
            </p>
            <div className="flex items-center gap-3">
              <Button onClick={save} disabled={busy === "save"}>{busy === "save" ? "Saving..." : "Save"}</Button>
              {saved && <Badge tone="up">Saved</Badge>}
            </div>
          </div>
        )}
      </Card>

      <Card title={`Accounts${platform.data ? ` (${platform.data.users})` : ""}`}>
        {!users.data ? <Skeleton className="h-40" /> : (
          <ul className="divide-y divide-line">
            {users.data.users.map((u) => (
              <li key={u.id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-sm">
                <div className="min-w-0">
                  <p className="font-medium">{u.name} {u.role === "owner" && <Badge tone="accent">You</Badge>}</p>
                  <p className="truncate text-muted">{u.email}</p>
                  <p className="text-xs text-muted">Joined {day(u.created_at)} · Last sign-in {day(u.last_login_at)} · {u.mode.replace("_", " ")} · {u.open_positions} open</p>
                </div>
                {u.role !== "owner" && (
                  <div className="flex items-center gap-2">
                    {!u.email_verified && <Badge tone="warn">Waiting</Badge>}
                    {!u.active && <Badge tone="down">Blocked</Badge>}
                    {!u.email_verified && u.active && (
                      <Button variant="ghost" disabled={busy === `a${u.id}`}
                        onClick={() => act(`a${u.id}`, () => api(`/api/admin/users/${u.id}/approve`, { method: "POST" }))}>Approve</Button>
                    )}
                    <Button variant="ghost" disabled={busy === `b${u.id}`}
                      onClick={() => {
                        if (u.active && !window.confirm(`Block ${u.email}? They are signed out and can't place new trades. Open trades keep their stops.`)) return;
                        act(`b${u.id}`, () => api(`/api/admin/users/${u.id}/active`, { method: "POST", body: JSON.stringify({ active: !u.active }) }));
                      }}>{u.active ? "Block" : "Unblock"}</Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
