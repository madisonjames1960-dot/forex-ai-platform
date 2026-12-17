"use client";
import { useEffect, useState } from "react";
import { canPromptInstall, INSTALL_EVENT, isIOS, isStandalone, promptInstall } from "@/lib/pwa";

const HIDE_KEY = "fxai_install_hidden";

// Offers to install the app. Android/desktop Chrome: a real Install button. iPhone: the Share steps.
export default function InstallApp({ compact = false }: { compact?: boolean }) {
  const [mode, setMode] = useState<"none" | "prompt" | "ios">("none");
  const [showSteps, setShowSteps] = useState(false);

  useEffect(() => {
    const update = () => {
      if (isStandalone() || window.localStorage.getItem(HIDE_KEY)) return setMode("none");
      if (canPromptInstall()) return setMode("prompt");
      setMode(isIOS() ? "ios" : "none");
    };
    update();
    window.addEventListener(INSTALL_EVENT, update);
    return () => window.removeEventListener(INSTALL_EVENT, update);
  }, []);

  if (mode === "none") return null;
  const hide = () => {
    window.localStorage.setItem(HIDE_KEY, "1");
    setMode("none");
  };

  if (compact) {
    const btn = "rounded-lg border border-accent/40 bg-accent/15 px-2.5 py-1 text-xs text-accent-2";
    if (mode === "prompt") return <button onClick={() => promptInstall()} className={btn}>Install</button>;
    return (
      <div className="relative">
        <button onClick={() => setShowSteps((v) => !v)} aria-expanded={showSteps} className={btn}>Install</button>
        {showSteps && (
          <div className="absolute right-0 top-9 z-30 w-72 rounded-xl border border-line bg-panel p-3 text-xs shadow-xl">
            <p className="font-medium">Install on iPhone</p>
            <IosSteps />
            <div className="mt-2 flex gap-3">
              <button onClick={() => setShowSteps(false)} className="text-muted underline">Close</button>
              <button onClick={hide} className="text-muted underline">Don&apos;t show again</button>
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-accent/30 bg-accent/10 p-3 text-sm">
      <p className="font-medium">Install Forex AI on this device</p>
      {mode === "prompt"
        ? <p className="mt-1 text-muted">Opens like an app, full screen, and can show trade alerts.</p>
        : <IosSteps />}
      <div className="mt-2 flex gap-3">
        {mode === "prompt" && <button onClick={() => promptInstall()} className="rounded-lg bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-2">Install app</button>}
        <button onClick={hide} className="text-xs text-muted underline hover:text-ink">Don&apos;t show again</button>
      </div>
    </div>
  );
}

function IosSteps() {
  return (
    <ol className="mt-1 list-decimal space-y-0.5 pl-4 text-left text-muted">
      <li>Open this site in Safari.</li>
      <li>Tap the Share button (square with an arrow).</li>
      <li>Tap <span className="text-ink">Add to Home Screen</span>, then Add.</li>
      <li>Open Forex AI from your Home Screen. Alerts work only from there (iOS 16.4 or newer).</li>
    </ol>
  );
}
