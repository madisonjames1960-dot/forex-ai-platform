"use client";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import AISettingsCard from "@/components/AISettingsCard";
import BrokerAccountsCard from "@/components/BrokerAccountsCard";
import InstallApp from "@/components/InstallApp";
import InstrumentsCard from "@/components/InstrumentsCard";
import NotificationsCard from "@/components/NotificationsCard";
import RiskSettingsForm from "@/components/RiskSettingsForm";
import { Badge, Button, Card, Dot, ErrorNote, Skeleton } from "@/components/ui";
import { api, ApiError, savedUser, SystemStatus, token } from "@/lib/api";
import { usePolling } from "@/lib/usePolling";

type AuditItem = { id: number; actor: string; action: string; time: string };

export default function SettingsPage() {
  const status = usePolling(() => api<SystemStatus>("/api/system/status"), 60000, "", "status");
  const audit = usePolling(() => api<{ items: AuditItem[] }>("/api/system/audit?limit=15"), 60000, "", "audit");
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const s = status.data;
  // The server's price feed is the owner's to manage. Others only see their own broker accounts.
  const [owner, setOwner] = useState(false);
  useEffect(() => { queueMicrotask(() => setOwner(savedUser.get()?.role === "owner")); }, []);

  const runTest = async () => {
    setTesting(true);
    setTest(null);
    try {
      const r = await api<{ environment: string; currency?: string; account_alias?: string }>("/api/market/provider/test", { method: "POST" });
      setTest({ ok: true, text: `Connected to OANDA ${r.environment} account${r.account_alias ? ` "${r.account_alias}"` : ""} (${r.currency ?? "?"}).` });
    } catch (e) {
      setTest({ ok: false, text: e instanceof ApiError ? e.message : "Test failed" });
    } finally {
      setTesting(false);
      audit.refresh();
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-2xl font-semibold">Settings</h1>
        <p className="text-sm text-muted">Connections, operating mode and activity log.</p>
      </div>
      {status.error && <ErrorNote error={status.error} />}

      <BrokerAccountsCard />

      {owner && <Card title="Market data provider">
        {!s ? <Skeleton className="h-16" /> : (
          <div className="space-y-3">
            <div className="flex items-center gap-2"><Dot on={s.data_provider.configured} />
              <p className="font-medium">OANDA v20 ({s.data_provider.environment})</p>
              {s.data_provider.configured ? <Badge tone="up">Credentials set</Badge> : <Badge tone="warn">Not connected</Badge>}
            </div>
            {!s.data_provider.configured && (
              <p className="text-sm text-muted">
                For security, the token is set on the server, not in this browser. Add <code className="text-ink">OANDA_API_TOKEN</code> and <code className="text-ink">OANDA_ACCOUNT_ID</code> to the backend&apos;s environment variables (Vercel &rarr; forex-ai-api &rarr; Settings &rarr; Environment Variables), then redeploy. See the README for steps.
              </p>
            )}
            <Button variant="ghost" onClick={runTest} disabled={testing || !s.data_provider.configured}>{testing ? "Testing..." : "Test connection"}</Button>
            {test && <p className={`text-sm ${test.ok ? "text-up" : "text-down"}`}>{test.text}</p>}
          </div>
        )}
      </Card>}

      <Card title="Economic calendar">
        {!s ? <Skeleton className="h-10" /> : (
          <div className="space-y-2 text-sm">
            <div className="flex items-center gap-2"><Dot on={s.economic_calendar.configured} /><p className="font-medium">{s.economic_calendar.name === "forexfactory" ? "Forex Factory weekly calendar" : s.economic_calendar.name === "financecalendar" ? "Finance Calendar" : "Off"}</p>
              {s.economic_calendar.configured ? <Badge tone="up">Connected</Badge> : <Badge tone="warn">Not connected</Badge>}</div>
            <p className="text-muted">Free, no key needed. The app reads this week&apos;s events every few hours and blocks new trades 30 minutes either side of high-impact news. If the calendar can&apos;t be read for 26 hours, news risk counts as unknown and no trade opens. See the events on the <a href="/calendar" className="text-accent-2 underline">Calendar</a> page.</p>
          </div>
        )}
      </Card>

      <AISettingsCard />

      <InstallApp />
      <NotificationsCard />
      <SignInCard />
      <ChangePasswordCard />

      <Card title="Operating mode">
        {!s ? <Skeleton className="h-16" /> : (
          <div className="space-y-2 text-sm">
            <p><span className="font-medium">{s.mode === "paper" ? "Trading on" : "Trading off (analysis only)"}</span> <Badge tone="accent">Active</Badge></p>
            <p className="text-muted">Turn trading on or off on the <a href="/trading" className="text-accent-2 underline">Trading</a> page. The account you pick (paper, demo, signals or real money) decides what kind of money is used; the banner at the top always shows it. Real money is switched on only by you, below, never from chat.</p>
          </div>
        )}
      </Card>

      <InstrumentsCard />
      <Card title="Risk limits">
        <RiskSettingsForm />
      </Card>

      <Card title="Recent activity">
        {audit.error && <ErrorNote error={audit.error} />}
        {audit.data ? (
          <ul className="divide-y divide-line/60 text-sm">
            {audit.data.items.map((i) => (
              <li key={i.id} className="flex flex-wrap justify-between gap-2 py-2">
                <span><span className="text-ink">{i.action}</span> <span className="text-muted">by {i.actor}</span></span>
                <span className="text-xs text-muted">{new Date(i.time).toLocaleString()}</span>
              </li>
            ))}
            {audit.data.items.length === 0 && <li className="py-2 text-muted">No activity yet.</li>}
          </ul>
        ) : !audit.error && <Skeleton className="h-24" />}
      </Card>
    </div>
  );
}

function SignInCard() {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const signOutEverywhere = async () => {
    if (!window.confirm("Sign out on every phone and computer, including this one? You will need your password to sign in again.")) return;
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/sign-out-everywhere", { method: "POST" });
      token.clear();
      window.localStorage.removeItem("fxai_token_renewed");
      router.replace("/login");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not sign out. Try again.");
      setBusy(false);
    }
  };

  return (
    <Card title="Sign-in">
      <div className="space-y-3 text-sm">
        <p className="text-muted">You stay signed in on each device. The sign-in renews while you use the app and ends only after 30 days without opening it.</p>
        <p className="text-muted">Lost a phone, or signed in on someone else&apos;s device? Sign out everywhere at once.</p>
        <Button variant="ghost" onClick={signOutEverywhere} disabled={busy}>{busy ? "Signing out..." : "Sign out on all devices"}</Button>
        {error && <p className="text-down">{error}</p>}
      </div>
    </Card>
  );
}

function ChangePasswordCard() {
  const [f, setF] = useState({ current: "", next: "", confirm: "" });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const field = "mt-1 w-full rounded-xl border border-line bg-panel-2 px-3 py-2.5 text-sm outline-none focus:border-accent";
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setMsg(null);
    if (f.next !== f.confirm) { setMsg({ ok: false, text: "The new passwords don't match." }); return; }
    setBusy(true);
    try {
      const r = await api<{ access_token: string }>("/api/auth/change-password", { method: "POST",
        body: JSON.stringify({ current_password: f.current, new_password: f.next, confirm_password: f.confirm }) });
      token.set(r.access_token); // this device stays signed in; every other device is signed out
      setF({ current: "", next: "", confirm: "" });
      setMsg({ ok: true, text: "Password changed. Other devices have been signed out." });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : "Could not change the password. Try again." });
    } finally { setBusy(false); }
  };
  return (
    <Card title="Change password">
      <form onSubmit={submit} className="space-y-3 text-sm" autoComplete="on">
        <p className="text-muted">No email or SMS code needed: your current password proves it&apos;s you. At least 10 characters.</p>
        <label className="block">Current password<input type="password" autoComplete="current-password" required value={f.current} onChange={(e) => setF({ ...f, current: e.target.value })} className={field} /></label>
        <label className="block">New password<input type="password" autoComplete="new-password" required minLength={10} value={f.next} onChange={(e) => setF({ ...f, next: e.target.value })} className={field} /></label>
        <label className="block">Confirm new password<input type="password" autoComplete="new-password" required value={f.confirm} onChange={(e) => setF({ ...f, confirm: e.target.value })} className={field} /></label>
        <Button type="submit" disabled={busy}>{busy ? "Changing..." : "Change password"}</Button>
        {msg && <p className={msg.ok ? "text-up" : "text-down"}>{msg.text}</p>}
        <p className="text-xs text-muted">Forgot it? Sign out and use &quot;Forgot password&quot; on the sign-in page.</p>
      </form>
    </Card>
  );
}
