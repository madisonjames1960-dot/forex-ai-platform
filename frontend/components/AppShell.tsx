"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError, api, savedUser, token, type CachedUser } from "@/lib/api";
import ControlsBar from "./Controls";
import AccountBanner from "./AccountBanner";
import InstallApp from "./InstallApp";
import WakeScreen from "./WakeScreen";
import { useServerWake } from "@/lib/useServerWake";

const ADMIN = { href: "/admin", label: "Admin", icon: "M16 11a4 4 0 10-8 0 4 4 0 008 0zM4 21a8 8 0 0116 0" };

const NAV = [
  { href: "/overview", label: "Overview", icon: "M3 12l9-8 9 8M5 10v10h14V10" },
  { href: "/assistant", label: "Tutor", icon: "M4 5h16v11H8l-4 4V5zM8 9h8M8 12h5" },
  { href: "/markets", label: "Markets", icon: "M4 19V9m5 10V5m5 14v-7m5 7V8" },
  { href: "/intelligence", label: "Intelligence", icon: "M12 3a6 6 0 00-3.5 10.9V17h7v-3.1A6 6 0 0012 3zM9.5 20h5" },
  { href: "/calendar", label: "Calendar", icon: "M4 7h16v13H4zM4 11h16M8 3v4m8-4v4" },
  { href: "/trading", label: "Trading", icon: "M3 17l6-6 4 4 8-8M15 7h6v6" },
  { href: "/analytics", label: "Analytics", icon: "M4 20h16M7 16V9m5 7V5m5 11v-4" },
  { href: "/lab", label: "Lab", icon: "M9 3h6M10 3v6l-5 9a2 2 0 002 3h10a2 2 0 002-3l-5-9V3M7.5 15h9" },
  { href: "/settings", label: "Settings", icon: "M12 15a3 3 0 100-6 3 3 0 000 6zm7.4-3a7.4 7.4 0 00-.1-1.2l2-1.6-2-3.4-2.4 1a7.6 7.6 0 00-2-1.2L14.5 3h-5l-.4 2.6a7.6 7.6 0 00-2 1.2l-2.4-1-2 3.4 2 1.6a7.4 7.4 0 000 2.4l-2 1.6 2 3.4 2.4-1a7.6 7.6 0 002 1.2l.4 2.6h5l.4-2.6a7.6 7.6 0 002-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2z" },
];

function Icon({ d }: { d: string }) {
  return <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>;
}

export function Logo() {
  return (
    <div className="flex items-center gap-2">
      <div className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-to-br from-accent to-indigo-500 text-sm font-bold text-white">FX</div>
      <div className="leading-tight"><p className="text-sm font-semibold">Forex AI</p><p className="text-[11px] text-muted">Intelligence Platform</p></div>
    </div>
  );
}

// A sign-in lasts 30 days. While the app is used, swap it for a fresh one about once a day,
// so you only sign in again after 30 days of not opening the app at all.
const RENEWED_KEY = "fxai_token_renewed";
function renewSignIn() {
  const last = Number(window.localStorage.getItem(RENEWED_KEY) || 0);
  if (Date.now() - last < 20 * 3600 * 1000) return;
  api<{ access_token: string }>("/api/auth/refresh", { method: "POST" })
    .then((r) => {
      token.set(r.access_token);
      window.localStorage.setItem(RENEWED_KEY, String(Date.now()));
    })
    .catch(() => {}); // the current sign-in still works; try again next time
}

export default function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  // Open at once with the name saved on this device; the server check below runs in the background.
  const [user, setUser] = useState<CachedUser | null>(null);
  const wake = useServerWake();
  // Show the Forex AI loading screen only if the back end hasn't answered within a moment, so a fast answer never flashes it.
  const [showWake, setShowWake] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setShowWake(true), 700);
    return () => clearTimeout(t);
  }, []);

  useEffect(() => {
    if (!token.get()) router.replace("/login");
  }, [router]);

  // Ask who you are only once the back end has answered, so a slow start never signs you out.
  useEffect(() => {
    if (!wake.ready || !token.get()) return;
    const cached = savedUser.get();
    if (cached) queueMicrotask(() => setUser((u) => u ?? cached));
    api<CachedUser>("/api/auth/me")
      .then((u) => {
        setUser(u);
        savedUser.set(u);
        renewSignIn();
      })
      .catch((e) => {
        // Signed out (401) is already sent to the sign-in page by api(). If the back end is only slow,
        // stay here when we know who you are: each screen retries on its own.
        if (!(e instanceof ApiError && e.status === 0 && savedUser.get())) router.replace("/login");
      });
  }, [router, wake.ready]);

  const nav = user?.role === "owner" ? [...NAV, ADMIN] : NAV;
  const wide = pathname.startsWith("/overview"); // the trading terminal uses the full screen width

  const signOut = () => {
    token.clear();
    router.replace("/login");
  };

  if (!wake.ready || !user) {
    if (showWake) return <WakeScreen wake={wake} />;
    return (
      <div className="grid min-h-screen place-items-center p-6 text-center">
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-accent border-t-transparent" />
      </div>
    );
  }

  return (
    <div className="min-h-screen lg:flex">
      <aside className="hidden w-60 shrink-0 flex-col border-r border-line bg-panel/60 p-4 lg:flex">
        <Logo />
        <nav className="mt-8 flex flex-col gap-1">
          {nav.map((n) => {
            const active = pathname.startsWith(n.href);
            return (
              <Link key={n.href} href={n.href}
                className={`flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm transition ${active ? "bg-accent/15 text-accent-2" : "text-muted hover:bg-white/5 hover:text-ink"}`}>
                <Icon d={n.icon} />{n.label}
              </Link>
            );
          })}
        </nav>
        <div className="mt-6"><ControlsBar /></div>
        <div className="mt-4"><InstallApp /></div>
        <div className="mt-auto border-t border-line pt-4">
          <p className="truncate text-sm">{user.name}</p>
          <p className="truncate text-xs text-muted">{user.email}</p>
          <button onClick={signOut} className="mt-3 text-xs text-muted underline hover:text-ink">Sign out</button>
        </div>
      </aside>

      <header className="safe-top sticky top-0 z-20 border-b border-line bg-bg/90 backdrop-blur lg:hidden">
        <div className="flex items-center justify-between px-4 py-3">
        <Logo />
        <div className="flex items-center gap-3"><InstallApp compact /><ControlsBar compact /><button onClick={signOut} className="text-xs text-muted underline">Sign out</button></div>
        </div>
      </header>

      <main className={`pb-nav mx-auto w-full flex-1 p-4 sm:p-6 ${wide ? "max-w-[1680px]" : "max-w-6xl"}`}><AccountBanner />{children}</main>

      <nav className="safe-bottom fixed inset-x-0 bottom-0 z-20 flex overflow-x-auto border-t border-line bg-panel/95 backdrop-blur lg:hidden">
        {nav.map((n) => {
          const active = pathname.startsWith(n.href);
          return (
            <Link key={n.href} href={n.href} className={`flex min-w-[4.25rem] flex-1 flex-col items-center gap-1 py-2.5 text-[10px] ${active ? "text-accent-2" : "text-muted"}`}>
              <Icon d={n.icon} />{n.label}
            </Link>
          );
        })}
      </nav>
    </div>
  );
}
