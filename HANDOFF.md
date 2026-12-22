# Handoff notes

Plan doc (owner has it): "AI Forex Trading Platform — Architecture and Roadmap".

## Decisions made by the owner
- Data + demo broker: **OANDA v20 practice account**. Sources disagree on whether OANDA accepts Nigerian residents;
  if it refuses, add a **cTrader Open API** adapter (not MT5: its Python library is Windows-only and can't run on Render).
- Pairs: 7 majors (EUR_USD, GBP_USD, USD_JPY, AUD_USD, USD_CAD, USD_CHF, NZD_USD).
- **Free tiers only.** Hosting: Vercel (frontend) + Render free (backend) + Neon free (Postgres). No Redis
  (use a Postgres job queue when background jobs are needed). AI = Google Gemini free key (Phase 5).
- Economic calendar (Dec 18, owner's pick): **Forex Factory weekly feed** (free, no key, personal use; this week's
  events with High/Medium/Low impact; read every 3 hours; news risk counts as unknown if not read for 26 hours).
  Finance Calendar stays available with CALENDAR_PROVIDER=financecalendar + FINANCE_CALENDAR_API_KEY.
  Selling the platform later would need a licensed calendar.
- Render free sleeps, so the always-on price-watching worker (Phase 4+) runs on the owner's Windows PC during
  paper trading; it moves to a paid always-on host only before live trading.
- Owner wants a **chat screen like Workflux's command center** (Phase 5): ask questions, explain trades,
  safe commands like "pause new trades" / "emergency stop". Live trading must NEVER be enabled from chat.
- Owner's working rules: plan first, small tested stages, ask before major changes, simple explanations,
  never claim something works without testing, no fake data, no buttons that do nothing.

## Phase 1 — Foundation: DONE
Auth (single owner, setup key, lockout, audit), OANDA adapter, data validation, sessions, candles + cache
fallback, dashboard (overview, markets, chart, settings). See git history / code.

## Phase 2 — Market Intelligence: DONE (tested)
- `app/analysis/indicators.py`: SMA, EMA, RSI, ATR, MACD, Bollinger, ADX (Wilder, SMA-seeded). Checked against
  plain-loop reference implementations.
- `app/analysis/structure.py`: swings (no look-ahead, tested), HH/HL/LH/LL, break of structure, S/R zones
  (swings clustered within 0.5 ATR), regime (ADX + EMA50 slope + DI), volatility percentile.
- `app/analysis/service.py`: D/H4/H1 analysis (300 bars, complete candles only, needs 220), bias score,
  alignment, plain-English summary (rule-based, no AI). 60s cache.
- `app/analysis/conditions.py`: Suitable / Caution / Stand aside from market hours, fresh price, spread limits,
  data quality, news (30 min either side of high-impact events), session, volatility, direction.
- `app/analysis/scanner.py`: candidate ideas (trend pullback, breakout, range reversion) with evidence,
  "against" points and invalidation level. Labelled UNTESTED. Every scan is stored in `scan_results`.
- `app/calendar/`: Finance Calendar adapter (strict parsing: events without clear time/currency/impact are
  skipped and counted), refresh once per ~20h, call budget tracked in `api_usage`, 1-hour backoff after errors.
- Frontend: Intelligence page, Calendar page, pair page analysis + EMA20/50 + S/R lines, overview events card,
  settings calendar status. Desktop + mobile checked; no console errors.
- Tests: 44 pytest tests pass on real PostgreSQL. `next build` passes; eslint 0 errors (1 harmless warning).
- NOT yet verified: real OANDA and real Finance Calendar calls (need the owner's keys; the sandbox has no access).
  The calendar's free-plan field names are not fully published, so check the first real refresh: Calendar page
  shows "N events skipped" if the parser can't read them. If so, log one raw event and add its field names to
  `_first(...)` lists in `app/calendar/provider.py`.

## Phase 3 — Strategy Lab: DONE (tested)
- History: `app/lab/history.py` pages OANDA candles (price=MBA, 5000 per page, includeFirst=false after the first),
  stores the real open spread per candle (`candles.spread`), resumes from the last stored candle.
- Jobs: `app/jobs/queue.py` (Postgres, FOR UPDATE SKIP LOCKED, heartbeat, stale re-queue up to 3 tries, cancel),
  `app/jobs/worker.py` (thread inside the API when RUN_WORKER=true; or `python -m app.jobs.worker`).
- Strategies: `app/strategies/library.py`, 7 strategies v1.0 (trend following, breakout, momentum, mean reversion,
  price action, market structure, London breakout). `prepare()` builds arrays, `signal(i)` reads only index <= i.
  Swing points are only used after confirmation (`confirmed_swings`). Tests prove no look-ahead for all 7.
- Engine: `app/backtest/engine.py`. Entry at next bar open; buys at ask, sells at bid (+ slippage); real candle
  spread or typical spread; stop before target in the same bar; gap past stop fills at the worse open; gap past
  target fills only at the target; risk % sizing with leverage cap; exact USD conversion for the majors.
- Metrics: `app/backtest/metrics.py`. Validation: `app/backtest/validation.py` (70/30 split with tuning on IS only,
  4-window walk-forward, grid stability, 1.5x spread + 2x slippage stress, verdict rules in `decide()`).
- Results stored in `backtest_runs`. API in `app/lab/routes.py`. UI: `/lab` and `/lab/runs/[id]`.
- Sanity check: on pure random-walk data every strategy is rejected (no false "promising").
- Speed: ~21s per pair for all 7 strategies on 5 years of H1 (slower on Render free).
- Tests: 74 pytest tests pass. `next build` passes; eslint 0 errors.
- NOT yet verified on real OANDA history (needs owner's token).

## Phase 4 — Risk Engine + Paper Trading: DONE (tested)
- Risk engine `app/risk/engine.py`: pure, deterministic, no AI imports. Checks emergency stop, mode, new-trades switch,
  market hours, fresh price, spread, session, news (and calendar-unknown setting), daily/weekly loss (day starts
  17:00 New York), drawdown from peak, max open positions, one per pair, per-currency exposure, stop side and
  minimum distance, target and minimum reward:risk, size (risk % of equity, rounded down) and margin (leverage cap).
  Entry price comes from the live bid/ask; size is computed by the engine. 26 tests, one per rule.
- Settings in `risk_settings` (single row), changed only via PUT /api/risk/settings (bounds, daily<=weekly,
  risk<=daily, audited with before/after and a list of loosened fields). Never changed automatically.
- Broker interface + PaperBroker `app/execution/broker.py`: fills at ask/bid + slippage, idempotent
  client_order_id (unique in DB), balance updated on close. Positions table has `simulated` flag.
- Cycle `app/trading/cycle.py`: manages positions on M5 candles after entry (stop first) + live price + time exit,
  MFE/MAE; processes each closed H1 bar once per deployment (`last_bar_time`), signal -> risk -> broker;
  journals every decision (`decisions`); equity snapshots; heartbeat in `system_state`.
- Runner `python -m app.trading.runner` (owner's PC). "Run one cycle now" button for testing.
- Deployments only for latest Lab verdict 'promising' with the same strategy version.
- Controls: /api/system/mode (live -> 403 until Phase 7), /api/system/emergency-stop, /api/system/new-trades,
  close one / close all (typed confirmation). UI: Trading, Analytics, Settings risk form, controls on every screen.
- Tests: 110 pytest pass. Browser walkthrough done (start paper, switch on, cycle, close, emergency stop).
- Not done here: overnight financing (swap) is not simulated; paper fills ignore partial fills.

## Phase 5 — AI agent + assistant: DONE (tested)
- `app/ai/llm.py`: LLMClient interface + GeminiClient (REST v1beta generateContent, header x-goog-api-key, JSON mode,
  function calling). Model turns are appended VERBATIM so Gemini 3+ thought signatures are returned (required).
  Daily call cap in `ai_usage` (AI_DAILY_CALL_LIMIT), clear error messages (429/403/404). Key never logged or returned.
- `app/ai/decision_agent.py`: runs only after the risk engine approves; strict pydantic-validated JSON
  (APPROVE/REJECT/WAIT, confidence, reasoning, evidence for/against, invalidation, missing data). Invalid = ERROR.
  Per-deployment `ai_review`: off / advisory (record) / veto (only APPROVE trades; REJECT -> ai_rejected,
  WAIT or ERROR -> ai_wait). Stored on `decisions.ai_decision/ai_record`. Cannot change any trade value.
- `app/ai/assistant.py`: chat with read-only tools (status, account, positions, trades, decisions, analysis,
  overview, calendar, Lab results, performance, risk settings) + 2 safe actions (pause new trades, emergency stop).
  No tools exist for trading, releasing the stop, mode changes or risk changes. Slash commands work without AI.
  Chat stored in `chat_messages` with tools used and actions taken; actions are audited as "assistant (for user)".
- `app/ai/research.py`: deterministic findings + optional AI summary (no new numbers). `research_reports`.
- UI: Assistant page (command buttons + quick questions), AI settings card + test, AI review selector per strategy,
  AI verdict details in the decision journal, Research card on Analytics.
- Tests: 129 pytest pass (incl. Gemini request shape, thought signature round-trip, call cap, veto/advisory/error,
  AI not called when risk rejects, AI cannot change trades, assistant has no dangerous tools).
- NOT verified against the real Gemini API (no network/key in the build sandbox). First real check: Settings ->
  Test AI connection, then ask the assistant "/status" and one question.

## Phase 6 — OANDA practice broker: DONE (tested against a mock OANDA)
- `app/execution/oanda_broker.py`: OandaBroker (practice only; refuses environment 'live'). MARKET FOK orders,
  positionFill OPEN_ONLY, stopLossOnFill/takeProfitOnFill (GTC), tradeClientExtensions.id = client order id
  `fxai-{deployment}-{bar epoch}`. Before sending and after any unclear result (timeout, 5xx, missing tradeOpened)
  it looks up `/trades/@{id}`. Positions are created only from OANDA's trade/fill. Errors: BrokerRejected
  (cancel/400) -> journal `broker_rejected`; BrokerUncertain -> journal `unverified` (reconciliation resolves).
  close(): PUT /trades/{id}/close, P/L from tradesClosed realizedPL + financing; already-closed -> sync_closed().
- `app/execution/reconcile.py`: every cycle. Closes locally what OANDA closed (stop/target/elsewhere, with OANDA
  price and P/L), adopts `fxai-` trades missing locally, flags unknown trades / unit mismatches -> new trades OFF,
  audit `reconcile.mismatch`, issues shown on the Trading page.
- Cycle: `make_broker()` from `system_state.broker`; `broker_check()` (summary + USD check + reconcile) feeds
  the risk engine's new "Broker" check; OANDA positions get time exits only (OANDA holds SL/TP).
  Account numbers (balance, NAV, unrealised, margin) come from the OANDA summary. Equity snapshots are tagged by broker.
- `/api/system/broker` switch: only with no open positions, practice env, USD account, and no foreign trades open.
- Fixed bug: `decisions.outcome` column was too short for new outcomes (migration widens it).
- Tests: 143 pytest pass (fill from broker, idempotency, cancel, reject, timeout after fill, 5xx after fill,
  timeout without fill, crash-orphan adoption, broker-side stop, unknown trade, outage, manual close, switch guards).
- NOT yet verified against the real OANDA practice API (needs the owner's token). First real check: switch to
  OANDA practice with ONE strategy, tiny risk (0.1%), and watch the first order appear in the OANDA app with
  the same stop/target, then run a cycle and confirm "Last healthy check" updates.

## WEB APP ON VERCEL (LIVE, Dec 17 2026) — owner's choices
- Host EVERYTHING free on Vercel: Next.js frontend project + FastAPI backend project (Python serverless).
  Database: Neon (free) added via Vercel dashboard Storage -> Neon, linked to the backend project.
  NOT Render (owner's Render workspace already has 12 free services sharing 750 hours) and NOT Supabase
  (owner's 2 free active Supabase projects are used).
- Scheduler: cron-job.org (free) calls POST https://<backend>/api/cron/tick every 5 min with header
  `Authorization: Bearer <CRON_SECRET>`.
- Owner "might sell later": Vercel Hobby is personal/non-commercial only -> before selling, move to Vercel Pro
  or Cloudflare and add multi-user accounts (separate project). Keep code ready for that.
- Pro features chosen: installable phone app (PWA) with push alerts, and a desktop trading-terminal layout.
- GitHub repo: madisonjames1960-dot/forex-ai-platform (private). Vercel GitHub integration deploys from it.

### Backend: DONE (152 pytest pass)
- `app/db/session.py`: NullPool when env VERCEL is set (serverless; use Neon's POOLED connection string).
- `app/db/migrate.py`: Alembic upgrade at startup under a Postgres advisory lock (AUTO_MIGRATE=true default).
  Tested on an empty DB (24 tables) and safe to run twice.
- `run_worker` defaults to False on Vercel. Jobs are pausable: `JobContext.checkpoint()` saves partial
  results; `JobYield` re-queues without counting an attempt; backtest skips finished strategy x pair units;
  history sync resumes from stored candles. `worker.run_for(seconds)`.
- `app/system/cron.py`: `/api/cron/tick` (secret via Bearer, x-cron-secret or ?key=) runs one trading cycle
  under advisory lock, sends alerts, then works jobs for the rest of a 240 s budget. `/api/jobs/work`
  (logged-in) works jobs for 50 s; the Lab page should call it every few seconds while a job is queued/running.
- Push alerts `app/notify/`: VAPID Web Push (pywebpush). Tables push_subscriptions, notification_settings,
  notification_log (unique key = no duplicate alerts). Alerts: trade opened/closed, loss limit hit,
  reconciliation mismatch, broker error, emergency stop, AI vetoes (off by default). Endpoints /api/push/config,
  /subscribe, /unsubscribe, /settings, /test. Generate keys: `python -m app.notify.vapid`.
- Terminal data: GET /api/market/watchlist (bid/ask/spread, change % vs day open, 48 H1 closes for sparkline,
  cached 60 s), GET /api/risk/usage (daily/weekly loss, drawdown, open positions vs limits, currency exposure).
- `pywebpush` is in backend/requirements.txt; backend/.python-version = 3.12.

### Frontend: DONE (next build + eslint clean)
- Same-origin API: `lib/api.ts` API_URL defaults to "" (relative). `next.config.ts` rewrites `/api/:path*` to
  `${API_ORIGIN}/api/:path*` (build fails on Vercel if API_ORIGIN is missing; localhost:8000 in dev).
  `frontend/vercel.json` sends `x-vercel-enable-rewrite-caching: 0` on /api so Vercel never caches API answers.
  Tested locally: login, setup, health and all terminal endpoints work through port 3000.
- PWA: `app/manifest.ts`, icons in `public/icons` (made by Pillow), `public/sw.js` (never caches /api; push +
  notificationclick), `lib/pwa.ts`, `components/PwaRegister.tsx` (production only), `components/InstallApp.tsx`
  (Android install button; iPhone "Share -> Add to Home Screen" steps; can be hidden). Safe-area padding in globals.css.
- Settings -> `components/NotificationsCard.tsx`: turn on/off on this device, 4 alert switches, test alert,
  recent alerts. "Render" wording in Settings/Calendar/AI card now points to Vercel env settings.
- Overview = trading terminal (`components/terminal.tsx`): xl 3 columns (watchlist with sparklines | chart of
  selected pair | account, risk meter, sessions) + tabs (open positions / decision journal / upcoming events).
  Phones: one column, chart first. Old "Major pairs" table and events card replaced by watchlist + events tab.
- Lab: `lib/useJobDriver.ts` calls POST /api/jobs/work one at a time (5 s pause) while a job is active and the
  page is visible.

### Deploy: DONE (Dec 17 2026)
- Website: https://forexai.site (own domain since Dec 18; bought by the owner on Namecheap; DNS: A @ 216.198.79.1,
  CNAME www 23394ed70700d24c.vercel-dns-017.com; www.forexai.site redirects to forexai.site).
  Old address https://forex-ai-drab.vercel.app still works (Vercel project `forex-ai`, root `frontend`, env API_ORIGIN).
  (forex-ai.vercel.app belonged to another account.)
- Backend: https://forex-ai-api.vercel.app (Vercel project `forex-ai-api`, root `backend`, FastAPI, 300 s).
  Both projects deploy from GitHub main on every push.
- Neon database `neon-camel-kite` connected to forex-ai-api (sets DATABASE_URL and POSTGRES_* vars).
- Env on forex-ai-api: ENVIRONMENT=production, OANDA_ENVIRONMENT=practice, FRONTEND_ORIGINS =
  https://forexai.site,https://www.forexai.site,https://forex-ai-drab.vercel.app; VAPID_SUBJECT = the website URL. The owner made and added himself (Production only): JWT_SECRET,
  OWNER_SETUP_KEY, CRON_SECRET, VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, GEMINI_API_KEY, OANDA_API_TOKEN,
  OANDA_ACCOUNT_ID (OANDA v20 demo account). After any env change, redeploy forex-ai-api.
- Owner account created via /setup on Dec 17. OWNER_SETUP_KEY now does nothing (setup only works with no user).
- Verified live: /api/health ok, setup-status, setup page, no runtime errors.
- Calendar: Forex Factory weekly feed live since Dec 18 (default CALENDAR_PROVIDER=forexfactory, no env var needed).

### Still to do by the owner
1. Check live prices on Overview (OANDA practice) and Settings tests (AI, OANDA).
2. Install on phone, turn on alerts in Settings, send a test alert.
3. cron-job.org free job every 5 min: POST https://forex-ai-api.vercel.app/api/cron/tick,
   header Authorization: Bearer <CRON_SECRET>. Test run must return 200.

## Learn from a video (Dec 18 2026, owner said "Yes, build it")
- Lab page card "Learn from a video": owner pastes a public YouTube link (optional start/end minute). Gemini watches
  it (YouTube URL input, low media resolution) and fills a FIXED rule form (`app/strategies/rules.py` Recipe:
  conditions on close/open/high/low, EMA, SMA, RSI, ATR, ADX/DI, MACD, Bollinger, highest high/lowest low,
  swing points; stop = ATR / swing / pips; target = R multiple, always required; optional time exit and sessions).
  The AI never writes code. One text-only repair call if its JSON doesn't fit the form.
- Stored in `custom_strategies` (migration b8e2f4a6c1d3) as draft -> owner reads, edits, approves -> key
  `custom_<id>`, version `c<n>`. Only approved methods are visible to the Lab, deployments and the trading cycle
  (`app/strategies/registry.py` replaces direct STRATEGIES lookups). Editing rules bumps the version, sends it
  back to draft and switches off its deployments. Discard switches them off too. The 7 built-in strategies and all
  risk limits are unchanged; a learned method trades only after a 'promising' Lab result, practice only.
- Time limit: the website forwards /api to the backend and Vercel ends a forwarded request after 120 s, so the AI
  step is capped at about 110 s. Long videos: pick the minutes that explain the method.
- NOT yet verified: a real Gemini read of a YouTube video (needs the owner's key; tests use a fake AI).

## Later: Phase 7 — Controlled live deployment (only after weeks of clean practice trading)
1. Live unlock flow on Settings: requires ALL of: OANDA live credentials in env (separate OANDA_LIVE_* vars),
   owner re-enters password, typed confirmation, at least N practice trades with no reconciliation issues in the
   last 14 days, risk settings at or below "live starter" limits (e.g. 0.1% risk, 0.5% daily loss), and a
   successful test order flow. Unlock expires if conditions break.
2. Live broker = OandaBroker with environment 'live' allowed ONLY through that flow; mode 'live' in system_state.
3. Automatic shutdown: any reconciliation issue, broker error streak, data staleness, daily loss hit, or runner
   gap -> emergency stop ON (not just new trades off) + alert (email via Resend).
4. Live-specific dashboard banner, separate live analytics, and a kill switch that also closes all positions.
5. Never reachable from chat or AI.

## Multi-user + own broker accounts (Dec 18 2026, merged to main)
Owner asked: other people can sign up, and demo and real accounts work.
- Stage 1 (b6e8493): every user-owned table has user_id (`app/core/tenant.py`: `Owned` mixin, queries filtered
  to the bound user automatically, new rows stamped, unbound writes raise). Migration c9d1e2f3a4b5 gives all
  existing rows to the owner. Cron runs each active user in its own session. Auto-migrate runs only when
  VERCEL_ENV=production; backend branch previews are off (they would share the live Neon DB).
- Stage 2 (4c8bf8c): /signup, /verify, /forgot, /reset pages; /api/auth/register (5/IP/hour, 50/hour total,
  max_users), email via Resend when RESEND_API_KEY is set, else the owner approves users on /admin.
  Owner-only: Admin page, calendar refresh, market-data provider test.
- Stage 3 (d407f40): /api/brokers. Users connect their own OANDA account (number + token, checked with OANDA,
  token encrypted, `app/core/crypto.py`). Trading page picks the account. The owner may still use the server's
  OANDA_* practice account.
- Stage 4: real money (oanda_live), built but OFF. New real trades need ALL of: LIVE_TRADING_ENABLED=true on the
  server, the user's own unlock (password + typed REAL MONEY, 5 wrong tries per 15 min), a live account picked
  with no open positions, risk per trade <= 0.25% and daily loss <= 1%. Checked in set_broker, new-trades,
  every cycle and again inside OandaBroker.open. Broker error or reconciliation mismatch on real money ->
  emergency stop ON + alert. Open real trades are always managed and closable even after it is switched off.
  The AI/chat cannot turn any of this on. Do not set LIVE_TRADING_ENABLED without the owner's yes.

## Stage 5: MetaTrader (MetaApi) + cTrader (Dec 18 2026, owner said "both")
- Owner set LIVE_TRADING_ENABLED=true (his and a few friends' private use).
- `RealBroker` base in `app/execution/oanda_broker.py`; OandaBroker, MetaApiBroker (`metaapi_broker.py`) and
  CTraderBroker (`ctrader_broker.py`) share it. Same safeguards for all: live needs the user's unlock, orders are
  idempotent by client id (MetaApi clientId / cTrader label), lost answers are looked up before anything else,
  positions come only from the broker's own record, any real-money broker error turns on the emergency stop.
- Broker names are `{kind}_{practice|live}` (`app/brokers/service.py` BROKER_NAMES). broker_accounts.extra (JSON,
  migration d4e6f8a1b2c3) holds per-kind details.
- MetaApi: REST only. The MT password is sent to MetaApi at connect and never stored here. Removing the account
  here also removes it at MetaApi (stops its charge). METAAPI_MAX_ACCOUNTS caps all users together (default 1).
  Symbol suffix (EURUSD.a etc.) is found on the first check. Lots round DOWN to the symbol's step; orders below
  the smallest lot are skipped.
- cTrader: JSON over WebSocket (port 5036). OAuth: /api/brokers/ctrader/start -> cTrader -> /settings?code&state
  -> /api/brokers/ctrader/finish. Tokens encrypted per account; the refresh token rotates, so all accounts of one
  grant are updated together. Real cTrader accounts are skipped while LIVE_TRADING_ENABLED is off.
- Tests: 241 pass (MetaApi and cTrader against fakes built from their docs). NOT yet verified against the real
  services: the sandbox can't reach them and the keys are the owner's to create.
- Owner to do: METAAPI_TOKEN (metaapi.cloud, 7-day trial then about $30 a month per account) and
  CTRADER_CLIENT_ID / CTRADER_CLIENT_SECRET (openapi.ctrader.com app, redirect URI https://forexai.site/settings)
  on forex-ai-api, then redeploy.

## Pro upgrade (Dec 20 2026) — brief: "MASTER DEVELOPMENT PROMPT: UPGRADE FOREX AI …"
Audit + plan: `docs/UPGRADE_AUDIT_AND_PLAN.md`. Owner's choices: Exness via the **official Exness Trader API**
(exness-api.com; keys in the Exness Personal Area; Ed25519-signed requests; only "Exness trading accounts", fully
verified), phases A→F in order, M1/M5 analysis on demand only (free Vercel, 5-min cron).

### Phase A — DONE (295 pytest pass; next build + eslint clean; browser-checked desktop + phone)
- **Change password in Settings** (`POST /api/auth/change-password`): current password + new + confirm, policy
  (10+ chars, not repetitive, not the email name, not common), 5 wrong tries / 15 min → 429, all other devices
  signed out (session_version), this device gets a fresh token, audited. Forgot-password email flow unchanged.
- **Instrument catalogue** `app/market_data/instruments.py`: 7 majors, 16 minors, 6 exotics (SGD, HKD, SEK, NOK,
  ZAR, MXN), XAU_USD, XAG_USD, BTC_USD (broker_dependent: only when the broker lists it). No meme coins.
  Spread tables (risk + Lab) now come from it (majors' numbers unchanged). Timeframes M1, M5, M15, M30, H1, H4, D, W.
- **Broker discovery with real specs** `app/market_data/specs.py`, table `broker_instruments` (migration
  a1f2c3d4e5f6): OANDA `/instruments` (server data account `server:oanda` + users' OANDA accounts), MetaTrader via
  MetaApi symbol specification (lots → units), cTrader symbol details (1/100-unit volumes). Refreshed daily or via
  Settings → Instruments → Refresh. `spec_for()` picks the active account's specs.
- **Per-user instrument list** `risk_settings.enabled_instruments` (default majors), `GET/PUT /api/market/catalogue`,
  `POST /api/market/catalogue/refresh`. Screens (watchlist, scan, conditions, briefing, Lab, assistant overview)
  use the user's list ∩ what the data account prices. New risk check "Instrument switched on".
- **Sizing from specs**: risk engine `Spec(min_units, unit_step, max_units, available)`; always rounds DOWN;
  rejects when the broker minimum is above the risk budget (never raises risk). Crosses valued with a live
  conversion rate (`app/market_data/rates.py`, filled by every price read); **no rate → trade blocked, not
  guessed** (old code was wrong for crosses). Lab crosses use today's rate (approximation).
- Prices: the platform asks OANDA which catalogue instruments its account offers and prices those; if anything
  fails it falls back to the 7 majors.
- NOT verified against real OANDA/MetaApi/cTrader yet (sandbox has no access): first check Settings →
  Instruments → Refresh shows gold etc. as offered.

### Phase B — DONE (302 pytest pass; next build clean)
Risk engine (`app/risk/engine.py`, all pure, AI can't change them), new Settings fields (migration b2c3d4e5f6a7):
- **Total open risk** (default 2%): every open trade's risk to its stop + this trade ≤ cap. Meter "Open risk to stops".
- **Correlated risk** (default 1%): only open trades leaning the same way on a shared currency/metal
  (buy EUR/USD + buy GBP/USD + buy XAU/USD all = short USD) + this trade ≤ cap. `legs()`/`correlated()`.
- **Price moved since signal** (default 25% of stop distance): pre-trade slippage guard vs the signal bar close.
- **Stop vs volatility** (default 0.5× ATR14 of the signal timeframe; 0 = off). Built-in strategies use ≥1×ATR, so
  only custom recipes with very tight stops are affected.
- **Strategy switches** `PUT /api/risk/strategy-switch` (`risk_settings.disabled_strategies`): off on every pair; audited.
- Already existed and kept: emergency stop, close-all, new-trades switch (= autonomous on/off), per-pair deployments.
- Validation: correlated cap ≥ risk per trade; total cap ≥ correlated cap. Older pages that omit the new fields keep values.
- AccountState.open_positions tuples now carry a 4th item: risk to stop (USD).

### Phase C — DONE (306 pytest pass; next build clean)
- **Timeframe ladder** `GET /api/analysis/{pair}/ladder?tfs=` (service `ladder()`): W, D, H4, H1, M30, M15 by default;
  M5/M1 only when named (UI checkbox). Highest first; verdict aligned / pullback (higher vs lower disagree) /
  higher_* / mixed + plain-English summary. Short timeframes cached briefly (`CACHE_CAP`). The core D/H4/H1 analysis
  used by the scanner/conditions/trading is unchanged. Pair page chart now offers M1…W.
- **Lab metrics** (`backtest/metrics.py`): Sortino, recovery factor, time in market, monthly consistency
  (winning months %, best month's share, R by month), average nights held, swap.
- **Swap**: backtester counts rollovers (21:00 UTC, Wednesday ×3, `rollovers()`); `Costs.swap_pips_per_night`
  (0 normally — real swap varies by broker/direction); the cost stress test now also charges 0.5 pip per night.
- **Overfitting score** 0–100 (in→out drop 40, walk-forward efficiency 30, fragile settings 30) and a
  **recommendation**: approve (demo only) / monitor / modify / reject. A "promising" run with a high overfitting
  score is rejected and cannot be switched on. Old runs (no recommendation stored) behave as before.

### Phase G (owner asked for it, Dec 20) — DONE (319 pytest pass; build clean; Settings checked on phone)
Owner's 4 extras: trade management, losing-streak pause, weekend guard, demo record before real money.
- **Trade management** `app/trading/manage.py` (pure `plan()`) + `cycle.manage_trades()` every cycle for paper and
  the real broker: break-even (`be_at_r`, stop to entry + 0.05R), trailing (`trail_atr` × H1 ATR behind best price,
  starts at the break-even level or +1R), one partial close (`partial_at_r`, `partial_pct`). Stops only move to less
  risk and never across price. All OFF by default (Lab results don't include them). Broker methods `move_stop` /
  `close_part`: paper, OANDA (`PUT /trades/{id}/orders`, `PUT /trades/{id}/close {units}`), MetaApi
  (`POSITION_MODIFY` keeps TP, `POSITION_PARTIAL`), cTrader (`AMEND_SLTP` 2110 re-sends TP, partial `CLOSE_POSITION`).
  Only paper + OANDA are tested (mocks); MetaApi/cTrader follow their docs but are NOT verified against real servers.
  A broker error leaves the trade unchanged. Position keeps one row: `initial_stop`, `initial_units`,
  `partial_pnl_usd` (added at close for paper/OANDA; MetaApi/cTrader totals come from deals), `manage_note`.
- **Losing streak** (`max_losing_streak` 4, `streak_pause_hours` 24): account-wide and per strategy; break-even
  scratches don't count as losses. Shown on the risk meter.
- **Weekend**: no new trades in the last `weekend_cutoff_hours` (4) before Friday 17:00 NY; optional
  `close_before_weekend` closes everything in the last 30 min. Swap: real brokers' P/L already includes it;
  the Lab stress test charges it (Phase C).
- **Demo record before real money** (`min_demo_trades` 20, min 10): real-money orders need that many closed
  paper/practice trades of the same strategy+pair, average R > 0 and ≥ half the Lab's unseen-data expectancy.
- Not done (owner to decide): an always-on worker for M5/M15 strategies (free Vercel cron = 5 min, H1 only).

## More brokers + every pair (Dec 21 2026, branch more-brokers-all-pairs)
Ask (owner, passing on a user's complaint): add other API-token brokers, gold and silver, every pair open to the bot.
- Found: MetaApi and cTrader were built (Stage 5) but stay hidden until METAAPI_TOKEN / CTRADER_CLIENT_ID +
  CTRADER_CLIENT_SECRET are set on forex-ai-api; none are set. Pairs: users could pick at most 20, and a pair only
  trades once a strategy passed the Lab on it (kept: safety gate).
- **Capital.com** `app/execution/capital_broker.py` (kind `capital`, brokers `capital_practice|capital_live`): each user's
  login email + API key + API key password stored encrypted (JSON) because sessions last 10 min; session reused for
  8 min per serverless instance, one re-login on 401. No client order id at Capital.com, so idempotency = an
  unrecorded open position on the same epic + side opened at/after the signal's candle is ours (adopted, never
  resent). Fills from /confirms + /positions/{dealId}; closes from /history/activity (level) and
  /history/transactions (P/L, else estimated from price). Partial close not in the API: close_part keeps the trade
  whole. Epics: EURUSD style, GOLD, SILVER, BTCUSD. Sizes rounded down to minSizeIncrement, min 1 unit.
  Same safeguards: live needs server switch + user unlock + demo record; execution guard; reconcile.
  Tested only against a fake built from Capital.com's public docs (sandbox can't reach it). First real check:
  connect a Capital.com DEMO account, press Check, Refresh instruments.
- Instruments: up to all catalogue instruments (was 20), "Select all", a status + plain reason per pair
  (`no_prices | broker | off | trading | ready | needs_lab`), a "why the bot can't trade" list.
- Chat: tools get_broker_options + get_add_broker_link (button to /settings?add=<kind>); a message that looks like a
  key/token/password is hidden and never sent to the AI.
- Previews disabled for this branch in both vercel.json files (backend preview shares the live DB).
- Tests: 336 backend pass; tsc + next build pass; eslint: 1 pre-existing error in BrokerAccountsCard.tsx (cTrader effect).
- Live Dec 21 08:58 UTC (main 3dde10d; API dpl_EbAFuff3WEL55ggfp6ggMp8uoW38, web dpl_BbKouWNhN2KnsdDc7iVHLKhXK43N); health 200, cron tick 200.
- Tutor 503 fix (LIVE Dec 21 09:17 UTC, main 514b398, API dpl_HHYjkexgSfzgNphU5RvGzZnNkqzS): Google's gemini-3.1-flash-lite answered 503 "high demand" and the
  tutor had one model, no retry. llm.call(fallback=True) (assistant chat only) uses FallbackGeminiClient: configured
  model, then gemini-3.5-flash-lite, gemini-3.5-flash, gemini-2.5-flash; 404 retired 6 h, busy 90 s, one 2 s wait when
  all busy; plain message instead of the raw error. Decision agent, briefing, research and Lab keep one model.

## Signals only and "Ask me first" (Dec 21, branch more-brokers-all-pairs, NOT live yet)
- Signals only (broker "signals"): nothing sent to a broker. User types their account balance (PUT /api/signals/balance);
  each approved trade becomes a signal sized in 0.01 lots, followed at live prices (results, loss limits). Paper account untouched.
  GET /api/signals, POST /api/signals/{id}/action (took/skipped). Alerts for new signals, stop moves and endings.
- Paper and Signals borrow prices from a connected Capital.com or MetaTrader account for pairs the OANDA data account lacks
  (gold, silver). Prices only.
- "Ask me first" (app/trading/ideas.py): "I want to trade today" in the Tutor (works without the AI), /trade, or
  "Find a trade now" on the Trading page. Turns on ask_until (end of trading day, 17:00 New York). While on, the cycle makes
  TradeIdea rows instead of orders and sends "Approve or reject" alerts. Approve (POST /api/trade-ideas/{id}/approve) is a
  person's tap only; the AI has no approve tool. At approval: not expired (10 min), same account, emergency stop off,
  price within 25% of the stop distance, broker check, then every risk check again. Real money needs confirm_real.
- Migrations d5e6f7a8b9c0 (signals) and e6f7a8b9c0d1 (trade ideas) run automatically on deploy.

## Phase D — trade plans, honest confidence, NO TRADE, execution lock, trade memory (Dec 21 2026)
- `app/trading/plan.py` (pure): `build()` = one plan per trade (verdict, entry zone = entry to 25% of stop distance,
  stop/target/pips, reward:risk, units/lots/risk, strategy, timeframe, market type, evidence for/against from
  `intel/explain`, invalidation, news). `confidence()` uses ONLY the Lab's out-of-sample results: win chance with a 90%
  Wilson range; average R with a cautious 90% lower estimate (spread from avg win / avg loss; `trading/odds.py` now
  carries them). Levels: low (<20 trades or cautious R <= 0), medium (cautious R > 0), high (cautious R > 0.1 and 60+).
- Verdict: TRADE (cautious R > 0, 20+ unseen trades) / PRACTICE ONLY (Lab passed but edge not proven yet; paper,
  demo and signals still trade so a demo record can be built) / NO TRADE (no unseen results; or real money without a
  proven edge). Real money: the cycle records outcome `no_edge` and sends nothing (also if the plan can't be built).
  Only ever stricter; no risk check was loosened.
- Plan saved in `decisions.proposal.plan` and on trade ideas; `find_now` returns `verdict` + `no_trade_text`
  ("NO TRADE: insufficient statistical edge or unsuitable conditions." + reasons per strategy/pair).
- `app/execution/lock.py`: Postgres advisory lock per user + broker + account on its OWN connection (the session
  commits mid-order and may switch connections). Around every `broker.open` in the cycle and in idea approval;
  waits 8 s, then `ExecutionBusy` (nothing sent). Approval re-reads the idea inside the lock (double tap = 409) and
  real-money ideas use a stable client id `fxai-i{id}`.
- Trade memory: `positions.memory` (JSON, migration f7a8b9c0d1e2) saved once at open by `trading/memory.py`
  (how, market type, sessions, news, plan verdict/confidence, expected entry vs fill = slippage pips, spread, ATR,
  planned stop/target). `exit_quality()` compares the planned stop/target with the actual exit. Both in `_pos()`.
- UI: `components/TradePlan.tsx` (PlanView, MemoryView) on trade ideas, the decision journal and closed trades;
  outcome labels `no_edge` / `proposed`; Find a trade shows the NO TRADE text.
- Tests: 366 backend pass (7 new in `tests/test_plan.py`); tsc, eslint, next build clean.

## Phase E — analytics kept apart, account banner, real money before proof (Dec 21 2026)
- `app/trading/analytics.py` + `GET /api/trading/analytics?source=backtest|paper|demo|real|signals` (default = source of
  the account in use). Sources from `positions.broker`: paper | signals | `*_practice` = demo | `*_live` = real. Never
  mixed. Per source: metrics (+ avg entry slippage from trade memory), equity/drawdown of ONE account (current one, or
  the latest with snapshots), by strategy / pair / timeframe (all H1) / session / week / month / exit, best and worst 5.
  `source=backtest`: latest Lab run per strategy+pair, out-of-sample only. Every answer: `sources` (tab counts) and
  `compare` (Lab unseen vs paper/demo/real/signals per strategy+pair; health as_tested / weaker / losing / too_early once
  10+ demo or paper trades). Assistant tool get_performance returns the same per-source view.
- Banner on every screen (`components/AccountBanner.tsx`, from `/api/system/status` → `account`): Analysis only /
  Paper / Signals only / Demo account (broker + label + last 4 digits) / REAL MONEY (red). Mode pill shows "Signals only".
- Real money before proof (owner asked to keep a way to trade real money): `system_state.real_unproven_at` (migration
  a8b9c0d1e2f3), `POST /api/system/real-unproven {on, password, confirm_text: "MY RISK"}` (5 wrong / 15 min, audited;
  OFF needs nothing). When on, a real-money plan that is NO TRADE only because the edge isn't proven yet becomes
  verdict "YOUR CHOICE" (`plan.owner_choice`) and may trade; a plan with NO unseen-data results stays NO TRADE.
  Demo record, risk limits, live unlock and emergency stop unchanged. `live-lock` also clears it. UI: inside the
  real-money box in Settings → broker accounts (`components/RealUnproven.tsx`). No AI/chat tool for it.
- Tests: 373 backend pass (7 new in `tests/test_analytics.py`); tsc + next build clean; eslint: only the old cTrader effect error.

## Missed D/E items + your own strategies (Dec 21 2026)
**Missed items finished (owner said "Build all 4"):**
- Labels: "Trading on" / "Trading off (analysis only)", card title "Strategies".
- AI stop suggestions: `trading/stops.py`, `StopSuggestion` (migration `b9c0d1e2f3a4`). The assistant can only SUGGEST a
  stop move to LESS risk; the owner taps Approve on the Trading page; plain code rechecks it under the execution lock.
  Expires after 30 min. Tests: `test_stops.py`.
- Tutor reads plans and memory: assistant tools `get_trade_plans`, `get_trade_memory`.
- Exness Trader API: `execution/exness_broker.py` (Ed25519 signed requests, access-point discovery on exness.com only,
  202 + operation polling, stop attached or position closed, sync from close deals). Keys stored encrypted like other
  brokers; form in Settings. **NOT tested with a real Exness key** — tests use a fake that checks signatures.
  The API has no demo/real flag: the owner picks the account; real-money locks still apply.

**Your own strategies (owner asked: video not saving, plain words, file, see it on the chart):**
- Video fix: the video step now uses the backup Gemini models with the long time limit and low media resolution
  (`ai/llm.py` FallbackGeminiClient had capped every model at 30 s and dropped the video settings). The link is SAVED
  before the AI runs; if the AI fails, the item stays with the reason and a "Try again" button
  (`POST /api/lab/custom/{id}/retry`).
- New: `POST /api/lab/custom/from-text` (plain words, up to 20,000 characters; .txt/.md files are read as text in the
  browser) and `POST /api/lab/custom/from-file` (PDF only, checked by its first bytes, up to 3.5 MB, sent to Gemini,
  not stored). Same rule form, same Approve + Lab test before any trading.
- Chart: `GET /api/lab/custom/signals?strategy=&instrument=` runs the strategy's own code over finished 1-hour candles
  and returns Buy/Sell points. Pair page → "Show a strategy" draws arrows (drafts too, so you can check them).
  A marker is not a result; trading still needs the Lab's "promising" verdict.
- Assistant tools `get_my_strategies`, `get_strategy_on_chart` (read-only).
- Tests: `test_custom.py` (19), `test_ai.py` video-settings test. Full suite 392 passed.

## SLP strategy — stage 1 (Dec 22 2026; owner approved "Code SLP properly" + "Real limit order at broker")
Owner's PDF "SLP strategy rulebook for trading bots" could not fit the plain rule form (indicator rules on H1),
so SLP is coded as a built-in strategy: `app/strategies/slp.py` (key `slp`, timeframe M15, PDF defaults).
- 4-hour candles built from 15-minute ones, aligned to 17:00 New York, used only once closed (tested).
- Pools: last H4 swing low/high, equal lows/highs (0.1 x H4 ATR), previous day (17:00 NY), Asian range
  (20:00-00:00 NY). Sweep = close back within K=3; else breakout and the pool is deleted.
- Shift: close above the last confirmed 15m swing high before the sweep low within M=20, with displacement
  (body >= 1.0 x ATR or an FVG). POI: last bearish candle (else first FVG), untouched after leaving, in discount.
- Order: limit at zone top; stop below sweep low - (0.1 ATR + spread); target = first liquidity >= 2R that is
  still above the shift high (fixed a bug: levels already run were picked). Fills only 02-05 / 07-10 NY.
- Sells = the same code on flipped prices. No-lookahead test compares cut data vs full data.
- Engine (`backtest/engine.py`): limit orders (`Signal.entry/active_from/expires/invalid_close`,
  `Strategy.keep_pending`). Fill only through the price; fill candle counts the stop only. Old strategies unchanged.
- Lab: each strategy is tested on its own timeframe; 15-minute history download (max 3 years, protects the free DB).
- Chart: picking SLP switches to M15 and draws the newest setup's limit, stop and target.
- **Live trading for SLP is blocked** (deploy returns 409) until stage 2: live limit orders at each broker.
- Not in the Lab: news blackout, daily/weekly loss limits (live risk engine). Tests: `test_slp.py` (10). Suite 403.

## Switch on by choice + gold/silver from Exness (Dec 22 2026)
Owner: the agent kept saying NO TRADE because only Lab-"promising" strategies could be switched on; wants to
choose from the existing strategies. And gold/silver couldn't trade with Exness linked.
- `POST /api/trading/deployments {your_choice: true}` switches on any strategy (weak, rejected or never tested).
  `StrategyDeployment.owner_choice`, `backtest_run_id` nullable (migration `c0d1e2f3a4b5`). Never-tested = strategy
  defaults. Plans say "YOUR CHOICE" on paper/demo/signals. **Never real money**: cycle records `no_edge`, and approval
  of an idea on a live account is refused — even with "real money before proof" on. `GET /api/trading/choosable`.
  Trading page: "Use anyway" on non-passing rows, "Switch on by my choice" picker (`components/ChooseStrategy.tsx`).
  SLP excluded until its live stage. Agent's NO TRADE text now tells the owner about this option.
- Gold/silver: the platform's data account (OANDA) doesn't price them for this setup, and only Capital.com/MetaTrader
  could lend prices. Exness now lends prices too (`ExnessBroker.get_quotes` from S5 bid/ask candles,
  `get_candles`/`get_candles_page` from `/v1/market-data/.../candles`), in `broker_feed` and `price_account`.
  History downloads and charts for gold use it. **Not tested with the real Exness key** (fake server only).
- Tests: `test_your_choice.py` (3), Exness price test. Suite 407.

## SLP stage 2 — live limit orders (Dec 22 2026; owner: "Fix stage 2 so I can switch slp on")
SLP can now be switched on (by choice until the Lab passes it). Live flow, `app/trading/limits.py`:
- `PendingOrder` table (migration `d1e2f3a4b5c6`): waiting -> placed -> filled | cancelled.
- Cycle reads each strategy's own timeframe (SLP: M15, 1300 candles). An SLP signal -> risk engine sized from the
  LIMIT price (`Proposal.limit_entry`; refuses if price is already past it) -> `limits.create`. Window by the clock
  (`SLP.order_window`: London 02-05 / New York 07-10 New York time, weekdays). Live stop adds today's spread
  (`stop_adds_spread`, rulebook's "0.1 x ATR + spread").
- Each cycle `limits.manage`: fills, then cancel rules on finished candles (window over, target first, close beyond
  zone, 4-hour bias changed, zone touched before the window), stop conditions (emergency stop, trading off, new trades
  paused, strategy off), and at window open every risk check again before sending.
- Waiting/placed orders count as open trades in every risk check (`cycle.with_pending`): one per pair, exposure,
  total/correlated risk, loss room.
- `limits.sync_fills` runs BEFORE reconciliation so a filled limit order is never "a trade opened elsewhere".
- Emergency stop cancels all limit orders first (`limits.cancel_everywhere` in `safety.liquidate_all`).
- Brokers (`place_limit` / `limit_state` / `cancel_limit`), stop+target sent WITH the order:
  OANDA LIMIT GTD + stopLossOnFill/takeProfitOnFill, found by client id; Capital.com working orders (LIMIT,
  goodTillDate); Exness POST /orders type limit (no expiry field: the bot cancels at window end); MetaApi
  ORDER_TYPE_*_LIMIT with expiration; cTrader LIMIT GOOD_TILL_DATE; paper fills when price trades THROUGH the limit;
  signals sends "place this limit order" / "cancel it" alerts.
- "Ask me first": an approved SLP idea becomes a limit order (`ideas._approve_limit`).
- API: `GET /api/limit-orders`, `POST /api/limit-orders/{id}/cancel`. Trading page: "Limit orders" card.
- By-choice strategies still never use real money.
- Tests: `test_limit_orders.py` (14, incl. the real SLP code live on paper), `test_limit_brokers.py` (5 brokers vs
  fakes). Suite 426. **No broker's limit orders have been tried against the real broker yet.**

## Fix: "Ask me first" never ran in the background (Dec 22 2026)
Seen on the owner's live account: trading off + "Ask me first" on, two strategies switched on, decision journal
empty, "Runner not seen for 501 min". Cause: `cron.users_to_run` only ran users with trading on (or open trades),
so with trading off the bot never looked for trades to ask about. Now also runs users with `ask_until` in the
future and users with waiting limit orders. Test: `test_multi_user.py::test_cron_runs_ask_me_first_users...`.
Also seen: the owner's Exness demo 10001078393 reports a $0.00 balance (Settings showed $10,000 = paper account),
which sizes every Exness trade to zero. That's the account's balance at Exness, not a parsing bug (matches the API
schema); the owner needs to fund the demo in his Exness area.
Also seen live: "Broker: Exness: REQUEST_RATE_LIMIT". Every page load and bot check made a new ExnessBroker that
re-asked Exness for the server, instrument list, contract details and prices. Now `exness_broker._SHARED` keeps them
per account for the process (server/instruments/conditions 6 h, account settings 5 min, prices 10 s); trading
state (snapshot) is still read fresh. A 429 / RATE_LIMIT answer pauses all Exness reads for 60 s (orders still go).
Test: `test_exness_is_asked_once_and_pauses_when_told_to_slow_down`. Suite 428.
Owner chose: trade on Paper now (Exness demo shows $0), keep "Ask me first".

## Fix: stuck locks through Neon's pooler (Dec 22 2026)
Seen live: the owner's account skipped by the scheduler for minutes/hours ("Runner not seen for 501 min") while ticks
ran fine. Cause: session advisory locks (`pg_try_advisory_lock`) through Neon's POOLED address — the unlock can run
on a different server connection, so the lock stays held and every tick says "already running". The order lock had
the same flaw (would refuse every order as "another order is being sent"). Both now use `app/db/lease.py`: a row in
`leases` (migration `e2f3a4b5c6d7`) taken/released in one statement, expiring by itself (cycle 280 s, orders 120 s).
Also: Exness candles are read in pages of 1,000 (SLP on gold needs ~1,300). Tests: `test_lease.py`. Suite 432.
Owner's live setup now: Paper, trading on, Ask me first until 17:00 NY; switched on by choice: London breakout
GBP/USD + gold, Price action EUR/USD, Market structure EUR/USD, SLP gold.

## Fix: gold "candles not live" (Exness feed)
- `ExnessBroker.get_candles` now keeps the history it already read (in `_SHARED[...]["candles"]`) and, while it is
  fresh, asks Exness only for the newest `TAIL` = 30 candles each time. One request per check instead of 2+.
- `market_data.service.get_candles`: if the user's broker feed fails, the error is logged, then the platform's own
  data account (OANDA) is tried for live candles before falling back to stored (not live) candles.
- Tests: second call in `test_exness_long_history_comes_in_pages`; `test_broker_candle_failure_falls_back_to_platform_live_data`.

## Opportunity engine + manual approval 24/7 (not yet deployed; waiting for the owner's go-ahead)
- Manual approval: `system_state.auto_approve` (default false). `ideas.asking()` = a "find me a trade" window, or
  paper trading with auto off. The cycle sends nothing while `needs_tap`, and re-reads the switch right before any
  order. Only `POST /api/trading/automatic {on, confirm:"I want automatic trades"}` (owner) sets it; a static test
  checks nothing else writes it. "Ask me first" windows no longer end at 17:00 NY.
- Strategy conditions: `Strategy.conditions()` / `assess()` for all 8 built-ins and custom methods; tests prove they
  agree exactly with `signal()` and use no later prices. Signals and Lab results are unchanged (no version bump).
- Watchlist: `app/trading/watch.py`, table `opportunities` (migration `f3a4b5c6d7e8`). Every priced instrument x
  every strategy; scan every 4 min, 40 s budget, oldest instruments first. Stages: candidate / rejected / almost /
  developing / invalidated / none / no_data. score = rules met / rules (never a win chance). Complete setups get a
  dry-run risk check; permission checks are shown apart. `GET /api/watchlist`, `POST /api/watchlist/scan`.
- Cycle: "No setup this hour" replaced by the strategy's own summary; candles saved only the newest 50 per fetch.
- Lab: `app/lab/diagnose.py` + `GET /api/lab/diagnosis` (sample / logic / costs / overfit / conditions, with numbers);
  run page shows it; `Costs.commission_per_lot` (gold lot = 100 oz); slippage up to 50 pips; Lab lists every priced
  instrument (testing is not permission to trade).
- Strategy health: `activity` per running strategy (signals, outcomes, top blocks, vs Lab rate; flags "too quiet").
