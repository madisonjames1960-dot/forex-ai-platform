// Small API client. Calls go to this website's own address (/api/...), and Next.js forwards them to the
// backend (see the rewrites in next.config.ts). NEXT_PUBLIC_API_URL can still point straight at a backend.
export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "").replace(/\/$/, "");
const TOKEN_KEY = "fxai_token";

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string) {
    super(message);
  }
}

// The last real answer for each screen, kept in memory only while the app is open. A page you go back to
// shows it at once, then refreshes it from the server. It is dropped when you sign out.
const lastGood = new Map<string, unknown>();
export const screenCache = {
  get: <T,>(key: string) => lastGood.get(key) as T | undefined,
  set: (key: string, value: unknown) => {
    if (value !== null && value !== undefined) lastGood.set(key, value);
  },
  clear: () => lastGood.clear(),
};

// Your name and email, remembered on this device so the app can open without waiting for the server.
const USER_KEY = "fxai_user";
export type CachedUser = { name: string; email: string; role?: string };
export const savedUser = {
  get: (): CachedUser | null => {
    if (typeof window === "undefined") return null;
    try {
      const u = JSON.parse(window.localStorage.getItem(USER_KEY) || "null");
      return u && typeof u.name === "string" && typeof u.email === "string" ? u : null;
    } catch {
      return null;
    }
  },
  set: (u: CachedUser) => window.localStorage.setItem(USER_KEY, JSON.stringify({ name: u.name, email: u.email, role: u.role })),
};

export const token = {
  get: () => (typeof window === "undefined" ? null : window.localStorage.getItem(TOKEN_KEY)),
  set: (t: string) => window.localStorage.setItem(TOKEN_KEY, t),
  clear: () => {
    window.localStorage.removeItem(TOKEN_KEY);
    window.localStorage.removeItem(USER_KEY);
    lastGood.clear();
  },
};

function messageFrom(detail: unknown, fallback: string): { msg: string; code?: string } {
  if (typeof detail === "string") return { msg: detail };
  if (detail && typeof detail === "object") {
    const d = detail as { message?: string; error?: string };
    if (d.message) return { msg: d.message, code: d.error };
  }
  if (Array.isArray(detail) && detail[0]?.msg) return { msg: String(detail[0].msg) };
  return { msg: fallback };
}

// Requests that are safe to send again when the first try never reached Forex AI (it was still starting up):
// anything that only reads, and signing in.
const RETRY_POSTS = ["/api/auth/login"];
export const DOWN_MESSAGE = "Forex AI is down for maintenance right now. Your account and data are safe. Please try again later.";
function canRetry(path: string, init: RequestInit) {
  const method = (init.method || "GET").toUpperCase();
  return method === "GET" || RETRY_POSTS.some((p) => path.startsWith(p));
}

export async function api<T>(path: string, init: RequestInit = {}, timeoutMs = 70000): Promise<T> {
  try {
    return await apiOnce<T>(path, init, timeoutMs);
  } catch (e) {
    // Not reached yet because the back end is waking: wait for it (the loading screen shows meanwhile), then try once more.
    if (!(e instanceof ApiError && e.status === 0) || typeof window === "undefined" || !canRetry(path, init)) throw e;
    const { markNotReady, waitForWake } = await import("@/lib/useServerWake");
    const { isDown } = await import("@/lib/useServerWake");
    markNotReady();
    if (!(await waitForWake())) throw isDown() ? new ApiError(0, DOWN_MESSAGE, "database_unavailable") : e;
    return apiOnce<T>(path, init, timeoutMs);
  }
}

async function apiOnce<T>(path: string, init: RequestInit = {}, timeoutMs = 70000): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const t = token.get();
  if (t) headers.Authorization = `Bearer ${t}`;
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { ...init, headers: { ...headers, ...(init.headers as object) }, signal: controller.signal });
  } catch {
    throw new ApiError(0, "Forex AI is still getting ready, or you're offline. Try again in a moment.");
  } finally {
    clearTimeout(timer);
  }
  // Only Forex AI's own JSON answers count. Anything else (an error page or a holding page while the back end
  // starts up) is treated as "not ready yet" and never shown.
  const type = res.headers.get("content-type") || "";
  if (type.includes("text/html") || ([502, 503, 504].includes(res.status) && !type.includes("application/json"))) {
    throw new ApiError(0, "Forex AI is still getting ready. Try again in a moment.");
  }
  if (res.status === 401 && !path.startsWith("/api/auth/login")) {
    token.clear();
    // A full page load on purpose: it drops all signed-in state. This runs outside React, so no router here.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    if (typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) window.location.href = "/login";
  }
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    /* empty body */
  }
  if (res.status === 503 && (body as { code?: string })?.code === "database_unavailable") {
    // Forex AI can't reach its data right now: same path as "not ready", so the "back soon" screen shows.
    throw new ApiError(0, DOWN_MESSAGE, "database_unavailable");
  }
  if (!res.ok) {
    const { msg, code } = messageFrom((body as { detail?: unknown })?.detail, `Request failed (${res.status})`);
    throw new ApiError(res.status, msg, code);
  }
  return body as T;
}

// Types shared across pages
export type Price = {
  instrument: string; name: string; bid: number; ask: number; mid: number; spread_pips: number;
  time: string; tradeable: boolean; age_seconds: number; market_open: boolean; stale: boolean; valid: boolean;
};
export type PricesResponse = { source: string; server_time: string; prices: Price[]; missing: string[] };
export type Session = { name: string; active: boolean; local_time: string; hours: string };
export type SessionsResponse = { market_open: boolean; sessions: Session[]; utc_time: string };
export type SystemStatus = {
  environment: string; phase: { current: number; name: string; next: string }; mode: string;
  new_trades_enabled: boolean; emergency_stop: boolean; live_trading_available: boolean; live_unlocked?: boolean;
  data_provider: { name: string; configured: boolean; environment: string }; database: string;
  economic_calendar: { name: string; configured: boolean };
  ai: { provider: string; configured: boolean; model: string };
};
export type CandleBar = { time: number; open: number; high: number; low: number; close: number; volume: number; complete: boolean };
export type Quality = { ok: boolean; total: number; duplicates_removed: number; bad_bars_removed: number;
  gaps: string[]; gap_count: number; out_of_order_fixed: boolean; last_bar_complete: boolean };
export type CandlesResponse = { instrument: string; granularity: string; source: string; live: boolean;
  warning: string | null; candles: CandleBar[]; quality: Quality | null };

export function decimals(instrument: string) {
  if (instrument === "XAU_USD" || instrument === "BTC_USD") return 2;
  if (instrument === "XAG_USD") return 4;
  return instrument.endsWith("JPY") ? 3 : 5;
}

// ---- Phase 2: analysis, scanner, calendar ----
export type Zone = { low: number; high: number; mid: number; touches: number };
export type TfAnalysis = {
  ok: boolean; reason?: string; bars: number; close?: number; bias?: "bullish" | "bearish" | "neutral";
  structure?: { trend: string; highs: string | null; lows: string | null; last_swing_high: number | null; last_swing_low: number | null };
  break_of_structure?: string | null;
  regime?: { regime: string; adx: number | null; direction: string | null };
  rsi?: number; macd_hist?: number; macd_cross?: string | null; atr_pips?: number;
  volatility?: { state: string; percentile: number | null };
  ema?: { ema20: number; ema50: number; ema200: number };
  zones?: Zone[]; support?: Zone | null; resistance?: Zone | null;
  data?: { live: boolean; source: string; quality_ok: boolean | null; warning: string | null };
};
export type Check = { name: string; status: "pass" | "warn" | "fail"; detail: string };
export type Conditions = { status: "suitable" | "caution" | "stand_aside"; checks: Check[] };
export type Candidate = { setup: string; direction: "buy" | "sell"; timeframe: string; evidence: string[]; against: string[];
  invalidation: number; invalidation_note: string; risk_pips: number; status: string };
export type EventRisk = { known: boolean; blocking: CalEvent[]; next: CalEvent | null };
export type EventExplained = { what: string; currency: string; currency_name: string; why_it_matters: string; expected: string;
  actual: string; how_to_read: string; caution: string };
export type CalEvent = { title: string; currency: string; country?: string; time: string; impact?: string; all_day?: boolean; minutes_away: number;
  forecast?: string | null; previous?: string | null; actual?: string | null; explained?: EventExplained };
export type PairAnalysis = { instrument: string; timeframes: Record<"D" | "H4" | "H1", TfAnalysis>; alignment: string;
  summary: string; conditions: Conditions; candidates: Candidate[]; events: EventRisk; disclaimer: string; generated_at: string };
export type ScanRow = { instrument: string; alignment: string; summary: string; biases: Record<"D" | "H4" | "H1", string | null>;
  regime_h4: string | null; volatility_h1: string | null; conditions: Conditions; candidates: Candidate[] };
export type ScanResponse = { generated_at: string; pairs: ScanRow[]; disclaimer: string; calendar_connected: boolean };
export type CalendarResponse = { configured: boolean; refresh: { refreshed: boolean; reason?: string; message?: string; events?: number; skipped?: number; truncated?: boolean };
  usage: { provider: string; calls_today: number; daily_limit: number; calls_this_month: number; monthly_limit: number; last_success_at: string | null; last_error: string | null };
  events: CalEvent[]; server_time: string; limits?: string[] };

// ---- Phase 3: Strategy Lab ----
export type StrategyInfo = { key: string; name: string; version: string; description: string; timeframe: string;
  default_params: Record<string, number>; grid: Record<string, number[]>; custom?: boolean };
// Methods learned from a video. The rules are data checked on the server (app/strategies/rules.py).
export type RuleOperand = { ind?: string | null; period?: number | null; shift?: number; value?: number | null };
export type RuleCondition = { left: RuleOperand; op: string; right: RuleOperand };
export type RuleStop = { kind: "atr" | "swing" | "pips"; mult?: number | null; width?: number | null; buffer_atr?: number; pips?: number | null };
export type Recipe = { long: RuleCondition[]; short: RuleCondition[]; stop: RuleStop; target: { kind?: "rr"; rr: number };
  max_bars: number | null; sessions: ("asia" | "london" | "new_york")[] };
export type CustomMethod = { id: number; key: string; name: string; source_url: string; video_title: string | null; summary: string;
  rules: Recipe | null; plain: { buy: string[]; sell: string[]; stop: string; exit: string; sessions: string[] } | null; problem: string | null;
  notes: { can_copy?: "yes" | "partly" | "no"; why_not?: string[]; unclear?: string[]; assumptions?: string[]; pairs?: string[];
    kind?: "video" | "text" | "pdf"; failed?: string; source_text?: string; file_name?: string };
  learn_error?: string;
  status: "draft" | "approved"; version: number; created_at: string | null; updated_at: string | null };
export type Coverage = { instrument: string; timeframe: string; first: string; last: string; candles: number; with_spread: number };
export type Job = { id: number; kind: "history_sync" | "backtest"; params: Record<string, unknown>; status: "queued" | "running" | "done" | "failed" | "cancelled";
  progress: number; message: string | null; error: string | null; attempts: number; created_at: string; finished_at: string | null;
  result?: { runs?: RunRow[]; notes?: string[]; label?: string; saved?: Record<string, number> } | null };
export type RunRow = { run_id: number; strategy: string; strategy_name: string; instrument: string; verdict: Verdict;
  oos_trades: number; oos_expectancy_r: number | null; oos_profit_factor: number | null; wf_expectancy_r: number | null };
export type Verdict = "promising" | "weak" | "rejected" | "insufficient_trades";
export type Group = Record<string, { trades: number; win_rate: number | null; expectancy_r: number | null }>;
export type Metrics = { trades: number; win_rate: number | null; profit_factor: number | null; expectancy_r: number | null;
  avg_win_r?: number | null; avg_loss_r?: number | null; net_profit_usd?: number; net_return_pct: number | null; max_drawdown_pct: number | null;
  sharpe: number | null; max_consecutive_wins?: number; max_consecutive_losses?: number; avg_bars_held?: number; total_costs_usd?: number;
  exit_reasons?: Record<string, number>; by_session?: Group; by_year?: Group; by_direction?: Group;
  sortino?: number | null; recovery_factor?: number | null; exposure_pct?: number | null; avg_nights_held?: number | null;
  swap_usd?: number | null; consistency?: { months: number; positive_months_pct?: number | null; best_month_share_pct?: number | null;
    by_month_r?: Record<string, number> } };
export type Overfitting = { score: number; level: "low" | "medium" | "high"; meaning: string;
  parts: { in_vs_out_drop: number; walk_forward: number; fragility: number } };
export type Recommendation = { action: "approve" | "monitor" | "modify" | "reject"; text: string };
export type LabTrade = { direction: number; entry_time: string; exit_time: string; entry: number; exit: number; stop: number;
  target: number | null; units: number; pnl_usd: number; r: number; exit_reason: string; bars: number; cost_usd: number; reason: string };
export type RunDetail = { id: number; job_id: number; strategy: string; strategy_name: string; description: string; version: string;
  instrument: string; timeframe: string; period_start: string; period_end: string; params: Record<string, number>;
  costs: Record<string, number>; verdict: Verdict; created_at: string; label: string;
  diagnosis?: Pick<LabDiagnosisRow, "main" | "main_text" | "causes" | "numbers">;
  summary: { verdict: Verdict; reasons: string[]; chosen_params: Record<string, number>; bars: number; split_time: string;
    in_sample: Metrics; out_of_sample: Metrics;
    walk_forward: { trades: number; expectancy_r: number | null; win_rate: number | null; efficiency: number | null;
      windows: { start: string; end: string; params: Record<string, number>; train_expectancy_r: number | null; test_trades: number;
        test_expectancy_r: number | null; test_profit_factor: number | null }[] };
    stability: { oos_profitable_share: number | null; is_profitable_share: number; settings_tested: number };
    cost_stress: { expectancy_r: number | null; profit_factor: number | null; spread_multiplier: number; slippage_pips: number;
      swap_pips_per_night?: number; swap_usd?: number | null };
    overfitting?: Overfitting; recommendation?: Recommendation;
    equity_full: { time: number; value: number }[]; equity_oos: { time: number; value: number }[];
    oos_trades: LabTrade[]; skipped_signals_oos: number } };

// ---- Phase 4: risk + paper trading ----
export type ControlsState = { mode: "analysis_only" | "paper" | "live"; new_trades_enabled: boolean; emergency_stop: boolean };
export type PaperAccountInfo = { balance: number; equity: number; unrealised: number; realised_today: number; today_pnl: number;
  week_pnl: number; peak_equity: number; drawdown_pct: number; margin_used: number; open_positions: number;
  starting_balance: number; prices_missing_for: string[]; simulated: boolean; broker?: string; margin_available?: number | null;
  streak_pause?: string | null; strategy_pauses?: Record<string, string> };
export type PositionRow = { id: number; simulated: boolean; broker: string; broker_trade_id: string | null; strategy: string; version: string; instrument: string; direction: number;
  units: number; entry_price: number; stop: number; target: number | null; risk_usd: number; reason: string; status: "open" | "closed";
  opened_at: string; closed_at: string | null; exit_price: number | null; exit_reason: string | null; pnl_usd: number | null;
  r: number | null; mfe_pips: number; mae_pips: number; cost_usd: number; unrealised_usd?: number | null;
  initial_stop?: number | null; partial_pnl_usd?: number; manage_note?: string | null; memory?: TradeMemory | null;
  exit_quality?: { reason: string | null; exit: number; planned?: number; slippage_pips?: number; entry_slippage_pips?: number } | null };
export type SignalRow = PositionRow & { side: "Buy" | "Sell"; pair: string; lots: number; valid_until: string;
  dont_enter_beyond: number; price_now: number | null; state: "fresh" | "moved" | "running" | "closed"; stop_moved: boolean;
  action: "took" | "skipped" | null };
export type TradeIdea = { id: number; status: "pending" | "approved" | "rejected" | "expired" | "failed"; pair: string;
  instrument: string; side: "Buy" | "Sell"; direction: number; strategy: string; entry: number; stop: number; target: number | null;
  units: number; lots: number; risk_usd: number; reason: string; odds: string | null; broker: string; real_money: boolean;
  signals: boolean; price_now: number | null; created_at: string; expires_at: string; decided_at: string | null;
  note: string | null; position_id: number | null; plan?: TradePlan | null; risk_pct?: number | null; limit_entry?: boolean };
// Phase D: one structured plan per trade, with confidence only from unseen-data (out-of-sample) Lab results.
export type TradePlan = { verdict: "TRADE" | "PRACTICE ONLY" | "NO TRADE" | "YOUR CHOICE"; verdict_reason: string; pair: string; side: "Buy" | "Sell";
  direction: number; timeframe: string; strategy: string; strategy_name: string; entry: number | null; entry_zone: [number, number];
  stop: number; target: number | null; stop_pips: number; reward_to_risk: number | null; units: number; lots: number; risk_usd: number;
  regime: string | null; regime_text: string | null; evidence_for: string[]; evidence_against: string[]; invalidation: string;
  event_risk: string; label: string;
  confidence: { level: "high" | "medium" | "low"; trades: number; win_chance: number; win_low: number; win_high: number;
    expectancy_r: number | null; expectancy_low: number | null; expectancy_high: number | null; text: string; source: string } | null };
export type TradeMemory = { how: string; regime: string | null; regime_text: string | null; sessions: string[]; event_risk: string | null;
  plan_verdict: string | null; confidence: string | null; expected_entry: number | null; fill: number; slippage_pips: number | null;
  spread_pips: number | null; planned_stop: number; planned_target: number | null; saved_at: string };
export type TradeIdeaList = { asking: boolean; asking_until: string | null; items: TradeIdea[];
  approval_required: boolean; automatic: boolean; trading_on: boolean; automatic_locked?: boolean };
// Watchlist: every strategy on every supported instrument. score = share of the strategy's entry rules met (never a win chance).
export type WatchStage = "candidate" | "rejected" | "almost" | "developing" | "invalidated" | "none" | "no_data";
export type WatchCheck = { approved: boolean; direction: "buy" | "sell"; entry: number; limit: boolean; stop: number; target: number | null;
  units: number; risk_usd: number; risk_pct: number; reason: string; failed: { name: string; detail: string }[]; passed: number };
export type WatchItem = { id: number; strategy: string; strategy_name: string; instrument: string; pair: string; timeframe: string;
  direction: "buy" | "sell" | null; ready: boolean; score: number; met: number; total: number; summary: string;
  conditions: { name: string; met: boolean; detail: string }[]; invalidation: string;
  market: { label?: string; adx?: number | null; bias?: string; volatility?: string | null; support?: number | null; resistance?: number | null;
    structure?: string | null; timeframes?: { alignment?: string; bias?: Record<string, string | null> } };
  check: WatchCheck | null; price: number | null; data_ok: boolean; data_note: string; switched_on: boolean; lab_verdict: string | null;
  stage: WatchStage; stage_label: string; stage_note: string; bar_time: string | null; updated_at: string };
export type WatchList = { items: WatchItem[]; counts: Record<WatchStage, number>; stages: Record<WatchStage, string>;
  updated_at: string | null; instruments: string[]; note: string };
export type LabDiagnosisRow = { run_id: number; strategy: string; strategy_name: string; instrument: string; verdict: string; timeframe: string;
  main: string; main_text: string; causes: { cause: string; evidence: string }[];
  numbers: { oos_trades: number; oos_expectancy_r: number | null; is_expectancy_r: number | null; oos_gross_expectancy_r: number | null;
    oos_cost_r_per_trade: number | null; oos_profit_factor: number | null; oos_win_rate: number | null; oos_avg_win_r: number | null;
    oos_avg_loss_r: number | null; oos_max_drawdown_pct: number | null; walk_forward_expectancy_r: number | null;
    stressed_expectancy_r: number | null; settings_profitable_share: number | null; overfitting_score: number | null } };
export type LabDiagnosis = { total: number; counts: Record<string, number>; by_strategy: Record<string, Record<string, number>>;
  conclusion: string[]; causes: Record<string, string>; runs: LabDiagnosisRow[] };
export type SignalList = { on: boolean; balance: number | null; valid_minutes: number; items: SignalRow[] };
export type Deployment = { id: number; strategy: string; strategy_name: string; version: string; instrument: string; enabled: boolean;
  ai_review: "off" | "advisory" | "veto";
  params: Record<string, number>; backtest_run_id: number | null; owner_choice?: boolean; last_bar_time: string | null };
export type TradingOverview = { account: PaperAccountInfo; price_error: string | null; controls: ControlsState;
  runner: { last_seen: string | null; seconds_ago: number | null; running: boolean; message: string | null;
    auto_run_on?: boolean; auto_run_available?: boolean; auto_run_minutes?: number; auto_run_locked?: boolean };
  open_positions: PositionRow[]; deployments: Deployment[]; label: string;
  broker: { name: string; real_broker: boolean; last_ok: string | null; error: string | null; reconcile_issues: string[] } };
export type RiskCheck = { name: string; passed: boolean; detail: string };
export type DecisionRow = { id: number; time: string; strategy: string; instrument: string; bar_time: string; direction: number;
  outcome: "approved" | "rejected" | "ai_rejected" | "ai_wait" | "broker_rejected" | "unverified" | "no_edge" | "proposed" | "limit_order" | "limit_cancelled"; reason: string; proposal: Record<string, unknown>; checks: RiskCheck[];
  position_id: number | null; ai_decision: string | null; ai_record: AIRecord | null };
export type Eligible = { strategy: string; strategy_name: string; instrument: string; run_id: number; verdict: Verdict; version: string;
  eligible: boolean; why_not: string | null; tested: TestedOdds | null };

// How a strategy did on a pair in the Lab, on prices it never saw while being tuned (out-of-sample).
export type TestedOdds = { run_id: number; verdict: Verdict; trades: number; win_rate: number | null; expectancy_r: number | null;
  profit_factor: number | null; max_drawdown_pct: number | null; from: string | null; to: string | null };

export const decisionOdds = (d: DecisionRow) => (d.proposal?.tested ?? null) as TestedOdds | null;

// One plain line, the same wording as the phone alert.
export function oddsText(o: TestedOdds | null | undefined): string {
  if (!o || o.win_rate === null) return "";
  const avg = o.expectancy_r === null ? "" : `, average ${o.expectancy_r >= 0 ? "+" : ""}${o.expectancy_r.toFixed(2)}R per trade`;
  return `Tested on unseen prices: won ${o.win_rate}% of ${o.trades} trades${avg}.`;
}
export type RiskSettingsT = { risk_per_trade_pct: number; max_daily_loss_pct: number; max_weekly_loss_pct: number; max_drawdown_pct: number;
  max_open_positions: number; max_positions_per_currency: number; min_reward_risk: number; min_stop_pips: number; max_leverage: number;
  block_when_calendar_unknown: boolean; allowed_sessions: string[]; max_total_risk_pct: number; max_correlated_risk_pct: number;
  max_slippage_stop_pct: number; min_stop_atr: number; disabled_strategies?: string[];
  max_losing_streak: number; streak_pause_hours: number; weekend_cutoff_hours: number; min_demo_trades: number;
  be_at_r: number; trail_atr: number; partial_at_r: number; partial_pct: number; close_before_weekend: boolean; updated_at?: string | null; updated_by?: string | null };
export type GroupUsd = Record<string, { trades: number; win_rate: number; expectancy_r: number; net_usd: number }>;
export type Analytics = { metrics: { trades: number; win_rate?: number; profit_factor?: number | null; expectancy_r?: number; net_usd?: number;
  avg_win_usd?: number | null; avg_loss_usd?: number | null; max_consecutive_losses?: number; total_costs_usd?: number;
  avg_mfe_pips?: number; avg_mae_pips?: number; max_drawdown_pct: number; avg_entry_slippage_pips?: number };
  equity: { time: number; value: number }[]; drawdown: { time: number; value: number }[];
  by_strategy: GroupUsd; by_pair: GroupUsd; by_session: GroupUsd; by_exit: GroupUsd; rejection_reasons: Record<string, number>; label: string;
  by_timeframe: GroupUsd; by_week: GroupUsd; by_month: GroupUsd; best: TradeLine[]; worst: TradeLine[]; equity_account: string | null };
// Phase E: one source at a time (never mixed).
export type ResultSource = "backtest" | "paper" | "demo" | "real" | "signals";
export type TradeLine = { id: number; pair: string; side: "Buy" | "Sell"; strategy: string; closed_at: string | null; r: number; pnl_usd: number; exit_reason: string | null };
export type CompareCell = { trades: number; win_rate: number | null; expectancy_r: number | null; net_usd?: number } | null;
export type CompareRow = { strategy: string; pair: string; backtest: CompareCell; paper: CompareCell; demo: CompareCell; real: CompareCell;
  signals: CompareCell; health: "as_tested" | "weaker" | "losing" | "too_early" };
export type BacktestRow = { strategy: string; strategy_key: string; pair: string; verdict: string; trades: number; win_rate: number | null;
  expectancy_r: number | null; profit_factor: number | null; max_drawdown_pct: number | null; by_session: GroupUsd; run_id: number };
export type AnalyticsResponse = { source: ResultSource; current_source: ResultSource | "analysis"; label: string;
  sources: { key: ResultSource; title: string; trades: number; open: number }[]; compare: CompareRow[] }
  & ({ backtest: BacktestRow[] } | Analytics);

// ---- Phase 5: AI ----
export type ChatMsg = { id: number; role: "user" | "assistant"; content: string; tools_used: string[]; actions: string[]; source: "ai" | "command"; time: string };
export type AIStatus = { configured: boolean; provider: string; model: string;
  usage_today: { calls: number; limit: number; input_tokens: number; output_tokens: number; errors: number; last_error: string | null } };
export type Finding = { type: "info" | "warning" | "suggestion"; title: string; detail: string };
export type ResearchReportT = { id: number; findings: Finding[]; summary: string | null; time: string };
export type AIRecord = { decision?: string; confidence?: number; reasoning?: string; evidence_for?: string[]; evidence_against?: string[];
  invalidation?: string; missing_data?: string[]; error?: string; model?: string };

// ---- Web app: trading terminal ----
export type WatchRow = { instrument: string; name: string; bid: number | null; ask: number | null; mid: number | null;
  spread_pips: number | null; stale: boolean; market_open: boolean | null; change_pct: number | null; day_open: number | null;
  day_high: number | null; day_low: number | null; spark: number[]; live: boolean };
export type RiskMeter = { name: string; used: number; limit: number; unit: string; pct: number };
export type RiskUsage = { meters: RiskMeter[]; currency_exposure: { currency: string; positions: number; limit: number }[];
  risk_per_trade_pct: number; account: PaperAccountInfo };

export type BrokerKind = "oanda" | "capital" | "exness" | "ctrader" | "metaapi";
export type BrokerAccount = {
  id: number; kind: BrokerKind; title: string; environment: "practice" | "live"; label: string; account_id: string; detail: string;
  broker: string; token_hint: string; currency: string | null; checked_at: string | null; check_error: string | null; active: boolean;
};
export type BrokerAccounts = { accounts: BrokerAccount[]; broker: string; server_account: boolean; live_available: boolean; live_unlocked: boolean;
  live_problem?: string | null; kinds: Record<BrokerKind, boolean> };

// "oanda_live" -> { title: "OANDA", live: true }. Paper -> null.
const BROKER_TITLES: Record<string, string> = { oanda: "OANDA", ctrader: "cTrader", metaapi: "MetaTrader", capital: "Capital.com", exness: "Exness" };
export function brokerInfo(name: string | null | undefined): { title: string; live: boolean } | null {
  if (!name || name === "paper" || name === "signals") return null;
  const i = name.lastIndexOf("_");
  return { title: BROKER_TITLES[name.slice(0, i)] ?? name.slice(0, i), live: name.slice(i + 1) === "live" };
}

export interface StrategyMarker { time: number; direction: 1 | -1; price: number; entry?: number | null; stop: number; target: number | null; reason: string }
export interface PriceLevel { price: number; color: string; title: string }
export interface StrategySignals {
  strategy: string; name: string; instrument: string; timeframe?: string; markers: StrategyMarker[];
  candles_checked?: number; note: string;
}
