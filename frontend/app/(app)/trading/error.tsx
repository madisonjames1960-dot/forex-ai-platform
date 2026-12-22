"use client";

/** If the Trading page fails, say why (so it can be fixed) and offer a retry. */
export default function TradingError({ error, retry }: { error: unknown; retry: () => void }) {
  const msg = error instanceof Error ? error.message : String(error);
  return (
    <div className="space-y-2 rounded-xl border border-warn/40 bg-warn/5 p-4 text-sm">
      <p><b>The Trading page hit an error.</b> Your trades and settings are safe; nothing was changed.</p>
      <p className="break-words text-xs text-muted">Error: {msg}</p>
      <button className="text-xs underline" onClick={() => retry()}>Try again</button>
    </div>
  );
}
