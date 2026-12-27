"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { Logo } from "@/components/AppShell";
import ServerStatus from "@/components/ServerStatus";
import { token } from "@/lib/api";
import { useServerWake } from "@/lib/useServerWake";

// The public front page. It explains the platform while the server wakes up in the background,
// then you sign in. If you are already signed in, it goes straight to the app.

const FEATURES: { title: string; text: string; icon: string }[] = [
  {
    title: "Live prices and charts",
    text: "Live prices for 32 pairs, including gold and silver, from OANDA or your own broker, with charts from 5 minutes to daily.",
    icon: "M4 19V9m5 10V5m5 14v-7m5 7V8",
  },
  {
    title: "Market analysis",
    text: "Trend, key price zones and session times for each pair, plus a scan of all pairs at once.",
    icon: "M12 3a6 6 0 00-3.5 10.9V17h7v-3.1A6 6 0 0012 3zM9.5 20h5",
  },
  {
    title: "Signals with tested odds",
    text: "Each signal shows how its method did on past prices it never saw while being tuned. No guesses.",
    icon: "M3 17l6-6 4 4 8-8M15 7h6v6",
  },
  {
    title: "Strategy Lab",
    text: "Test trading methods on real history, with a fair split between the data used for tuning and unseen data.",
    icon: "M9 3h6M10 3v6l-5 9a2 2 0 002 3h10a2 2 0 002-3l-5-9V3M7.5 15h9",
  },
  {
    title: "Learn from a video",
    text: "Paste a trader's YouTube link. The AI writes their method as clear rules, and you approve them first.",
    icon: "M4 6h16v12H4zM10 9.5v5l4-2.5z",
  },
  {
    title: "Trade your way",
    text: "Methods that pass the Lab trade paper money, a broker demo account or, once you switch it on, real money. Or take signals and place trades yourself.",
    icon: "M4 7h16v10H4zM8 12h8M12 9v6",
  },
  {
    title: "Risk guard",
    text: "Daily and weekly loss limits, a drawdown limit, a cap on open trades and an emergency stop.",
    icon: "M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6l8-3z",
  },
  {
    title: "News calendar",
    text: "This week's economic events from Forex Factory. New trades pause near high-impact news.",
    icon: "M4 7h16v13H4zM4 11h16M8 3v4m8-4v4",
  },
  {
    title: "Alerts and assistant",
    text: "Phone alerts for trades, and an AI tutor that explains the market and finds trades for you to approve or reject.",
    icon: "M6 16V11a6 6 0 1112 0v5l2 2H4l2-2zM10 20a2 2 0 004 0",
  },
];

const STEPS = [
  { n: "1", title: "Research", text: "Watch prices, read the analysis and check the news calendar." },
  { n: "2", title: "Test", text: "Run methods in the Lab. Only methods that hold up on unseen data can trade." },
  { n: "3", title: "Trade", text: "Approved methods trade inside the risk limits, on paper, a demo or real money. You review every decision." },
];

function Icon({ d }: { d: string }) {
  return (
    <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d={d} />
    </svg>
  );
}

export default function Home() {
  const router = useRouter();
  const wake = useServerWake();

  useEffect(() => {
    if (token.get()) router.replace("/overview");
  }, [router]);

  return (
    <div className="min-h-screen bg-[radial-gradient(ellipse_at_top,rgba(139,92,246,0.20),transparent_55%)]">
      <header className="safe-top mx-auto flex max-w-6xl items-center justify-between px-4 py-4 sm:px-6">
        <Logo />
        <Link href="/login" className="rounded-xl border border-line px-4 py-2 text-sm font-medium hover:bg-white/5">Sign in</Link>
      </header>

      <main className="safe-bottom mx-auto max-w-6xl px-4 pb-16 sm:px-6">
        <section className="pt-8 pb-12 text-center sm:pt-16 sm:pb-16">
          <p className="mx-auto inline-flex rounded-full border border-accent/30 bg-accent/10 px-3 py-1 text-xs font-medium text-accent-2">
            Private platform · invite only
          </p>
          <h1 className="mx-auto mt-5 max-w-3xl text-3xl leading-tight font-semibold tracking-tight sm:text-5xl">
            Study the Forex market, test ideas, and practise trading with a safety guard.
          </h1>
          <p className="mx-auto mt-4 max-w-2xl text-base text-muted sm:text-lg">
            Forex AI watches the currency pairs, tests trading methods on real history, and runs the ones that hold
            up, first on practice money and then, if you choose, real money. Every trade passes independent risk checks first.
          </p>
          <div className="mt-6"><ServerStatus wake={wake} /></div>
          <div className="mt-6 flex flex-col items-center justify-center gap-3 sm:flex-row">
            <Link href="/login"
              className={`inline-flex w-full items-center justify-center rounded-xl px-6 py-3 text-sm font-medium text-white transition sm:w-auto ${wake.ready ? "bg-accent hover:bg-accent-2" : "bg-accent/70 hover:bg-accent"}`}>
              {wake.ready ? "Sign in" : "Sign in (getting ready)"}
            </Link>
            <a href="#features" className="inline-flex w-full items-center justify-center rounded-xl border border-line px-6 py-3 text-sm font-medium hover:bg-white/5 sm:w-auto">
              See what it does
            </a>
          </div>
          {wake.down && (
            <p className="mx-auto mt-3 max-w-md text-xs text-amber-300">
              Forex AI is down for maintenance right now. It will be back soon, and your account and data are safe.
            </p>
          )}
          {!wake.ready && !wake.failed && !wake.down && (
            <p className="mx-auto mt-3 max-w-md text-xs text-muted">
              Forex AI is getting ready for you. This takes a few seconds, sometimes up to a minute. Read on meanwhile.
            </p>
          )}
        </section>

        <section id="features" className="scroll-mt-6">
          <h2 className="text-center text-xl font-semibold sm:text-2xl">What it does</h2>
          <div className="mt-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {FEATURES.map((f) => (
              <div key={f.title} className="rounded-2xl border border-line bg-panel/80 p-5">
                <div className="grid h-10 w-10 place-items-center rounded-xl bg-accent/15 text-accent-2"><Icon d={f.icon} /></div>
                <h3 className="mt-4 font-semibold">{f.title}</h3>
                <p className="mt-1 text-sm leading-relaxed text-muted">{f.text}</p>
              </div>
            ))}
          </div>
        </section>

        <section className="mt-16">
          <h2 className="text-center text-xl font-semibold sm:text-2xl">How it works</h2>
          <ol className="mt-6 grid gap-3 sm:grid-cols-3">
            {STEPS.map((s) => (
              <li key={s.n} className="rounded-2xl border border-line bg-panel/80 p-5">
                <span className="grid h-8 w-8 place-items-center rounded-full bg-gradient-to-br from-accent to-indigo-500 text-sm font-bold text-white">{s.n}</span>
                <h3 className="mt-4 font-semibold">{s.title}</h3>
                <p className="mt-1 text-sm leading-relaxed text-muted">{s.text}</p>
              </li>
            ))}
          </ol>
        </section>

        <section className="mt-16 rounded-2xl border border-up/25 bg-up/5 p-5 sm:p-8">
          <h2 className="text-xl font-semibold">Built to be safe first</h2>
          <ul className="mt-4 grid gap-3 text-sm text-ink/90 sm:grid-cols-2">
            <li className="flex gap-2"><span className="text-up" aria-hidden>✓</span>Real money stays off until you switch it on for your own account with your password and a typed confirmation. A method needs a good demo record before it can trade real money.</li>
            <li className="flex gap-2"><span className="text-up" aria-hidden>✓</span>The risk guard checks every trade on its own. The AI can stop a trade, but never overrule the guard.</li>
            <li className="flex gap-2"><span className="text-up" aria-hidden>✓</span>Methods learned from a video wait for your approval before they can be tested or used.</li>
            <li className="flex gap-2"><span className="text-up" aria-hidden>✓</span>Every decision goes in a journal you can read, including the trades it chose not to take.</li>
          </ul>
          <p className="mt-5 text-xs text-muted">Results from past testing do not promise future results. Forex trading carries a risk of loss.</p>
        </section>

        <section className="mt-16 text-center">
          <ServerStatus wake={wake} />
          <div className="mt-4">
            <Link href="/login" className="inline-flex w-full items-center justify-center rounded-xl bg-accent px-6 py-3 text-sm font-medium text-white hover:bg-accent-2 sm:w-auto">
              Sign in to your platform
            </Link>
          </div>
          <p className="mt-6 text-xs text-muted">A private platform. The owner decides who can join.</p>
        </section>
      </main>
    </div>
  );
}
