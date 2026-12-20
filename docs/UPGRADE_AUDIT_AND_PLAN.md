# Forex AI — professional upgrade: audit and plan (20 Dec 2026)

Brief: "MASTER DEVELOPMENT PROMPT: UPGRADE FOREX AI INTO AN ADVANCED PROFESSIONAL FOREX TRADING INTELLIGENCE PLATFORM".
Rule followed: audit first, no rebuild, nothing removed, plan before code.

## 1. Audit — what already exists and works (main @ 2c601e7)

All **284 backend tests pass** (checked 20 Dec on a fresh PostgreSQL). Live at https://forexai.site (frontend) and
https://forex-ai-api.vercel.app (FastAPI on Vercel, Neon database), cron-job.org tick every 5 min.

| Area | State today |
|---|---|
| Users / auth | Multi-user, sign-up + email verify, forgot/reset by email link, 30-day sessions, sign out everywhere, lockout, audit. **No in-app "change password".** |
| Instruments | **7 majors only** (`market_data/instruments.py`). Spread limits and typical spreads are **hard-coded per pair**. |
| Market data | OANDA v20 (quotes, candles, history paging). Candles stored with real spread. Validation of stale/bad data exists. |
| Analysis | Indicators (SMA/EMA/RSI/ATR/MACD/Bollinger/ADX), swings, HH/HL, break of structure, S/R zones, regime (ADX + slope), volatility percentile, alignment. **Timeframes D / H4 / H1 only.** Conditions: Suitable / Caution / Stand aside. |
| Calendar | Forex Factory weekly feed, news block ±30 min of high impact. |
| Strategy Lab | 7 built-in strategies + "learn from a video" custom rules. Backtest: next-bar entry, bid/ask, real spread, slippage, gaps. **Validation already strong:** 70/30 out-of-sample, 4-window walk-forward, parameter stability, cost stress test, verdict promising/rejected. Metrics: win rate, profit factor, expectancy, avg win/loss R, drawdown, Sharpe, streaks, costs, by session/year/direction. **Missing:** Sortino, recovery factor, exposure, consistency score, swap in backtests. |
| Risk engine | Plain code, no AI. 20+ checks: emergency stop, mode, new-trades switch, broker health, market hours, live price, spread, session, news, daily/weekly loss, drawdown, max positions, one per pair, per-currency exposure, stop side/distance, target and min R:R, daily/weekly loss room, size, margin. **Missing:** total open risk, correlated exposure (beyond same currency), max slippage, ATR sizing, per-instrument/per-strategy switches. **Sizing uses hard-coded USD conversion for majors**, not the broker's contract specs. |
| Brokers | Paper; OANDA practice + live; MetaTrader 4/5 via MetaApi (paid after trial); cTrader Open API. Idempotent client ids, lost-answer lookup, broker-held SL/TP, reconciliation, real money behind server switch + user unlock. **None verified against the real services yet** (handoff says owner must check). **No Exness.** No instrument discovery from the broker. |
| AI | Gemini: decision agent (advisory/veto only, cannot change trades), assistant with read-only tools + pause/emergency stop, research summaries, tutor/briefing/explanations. |
| Analytics | Equity + drawdown curve, metrics, by strategy/pair. **Missing:** by timeframe/session/week/month, best/worst, demo vs live vs backtest separation view. |
| Trading memory | Decisions journal, audit log, MFE/MAE. Partial (no regime/slippage per trade stored). |
| UI | Terminal-style overview, Markets, Intelligence, Calendar, Trading, Lab, Analytics, Assistant, Settings, Admin; phone app (PWA) + push alerts. |

## 2. Exness — verified options (researched 20 Dec 2026)

1. **Exness Trader API (official, new in 2026).** Developer portal exness-api.com; keys created in the Personal Area
   (API page). REST + WebSocket; requests signed with Ed25519 (`EXN-API-KEY`, `EXN-TIMESTAMP`, `EXN-DATA`,
   `EXN-SIGN`) and an **idempotency key header**; account, instruments + conditions, orders, live events.
   Limits per method (`/v1/configuration/accounts/{id}/limits`).
   **Limits:** Exness help centre says only "Exness trading accounts" can use it — **standard MetaTrader accounts
   cannot connect**; account must be fully verified (ID + address). Demo support not stated. Parts of the reference
   (stop-loss/take-profit fields, positions, history) are not public without login — must be confirmed with the
   owner's own key. Exness does not serve US clients, so calls from Vercel's US region may be refused → may need a
   small non-US gateway (same pattern already used for MarketMind: Vercel Frankfurt).
2. **Exness MT5 accounts through MetaTrader.** Works for every Exness MT5 account (demo and real).
   a) The existing **MetaApi** adapter can connect to `Exness-MT5Real*` / `Exness-MT5Trial*` servers today
      (7-day trial, then about $30/month per account).
   b) A **free MT5 connector on the owner's Windows PC** (MetaTrader5 Python package) — free, but only while the PC
      and MT5 are on.

Nothing here assumes a "universal public Exness API".

## 3. Gaps vs the brief (what must be built)

1. Instruments: majors + minors + selected exotics + XAUUSD + XAGUSD + BTCUSD (only where the broker lists it).
   **Broker instrument discovery** with real specs (contract size, min/max/step volume, tick size/value, pip,
   digits, margin, commission, swap, sessions, status) and **symbol mapping** (suffixes/prefixes).
2. Position sizing from the broker's specs and account currency (replace hard-coded USD maths); reject when the
   smallest size is above the risk limit.
3. Risk: total open risk, correlated exposure groups, max slippage, ATR sizing option, per-instrument and
   per-strategy switches, autonomous on/off switch, spread limits from instrument data (not hard-coded).
4. Analysis on M1–W1: W1/D1/H4 context, H1/M30/M15 setup, M5/M1 timing (on demand; serverless can't stream M1).
   Regimes extended: breakout, reversal, event-driven, low/high volatility.
5. Lab metrics: Sortino, recovery factor, exposure, consistency, swap; overfitting score; candidate selection
   by regime; status approve / monitor / modify / reject.
6. Brain: one structured trade plan (entry zone, SL, TP, size, strategy, regime, timeframe, evidence for/against,
   calibrated confidence from out-of-sample results, invalidation, event risk) and an explicit
   "NO TRADE — insufficient statistical edge or unsuitable conditions" result.
7. Execution: modify SL/TP, verify every broker answer, execution lock per account.
8. Analytics: by timeframe, session, week, month, best/worst; separate backtest / paper / demo / live tabs.
9. Trading memory per trade: regime, conditions, expected vs actual, slippage, execution quality.
10. In-app password change (current password, policy, rate limit, sign out other sessions).
11. Exness broker (method chosen by the owner, see §2).
12. Clear active-account/mode banner everywhere (Analysis / Backtest / Paper / Demo / Live).

## 4. Phased plan (each phase: tests + browser check + deploy + live check)

| Phase | Content |
|---|---|
| A | Password change; instrument catalogue (all pairs, metals, BTCUSD flagged) + broker discovery and specs for OANDA/MetaApi/cTrader/paper; spec-based sizing; spreads/limits from data. |
| B | Risk upgrades (open risk, correlation groups, slippage, ATR sizing, switches, autonomous switch). |
| C | Multi-timeframe M1–W1 analysis + richer regimes; Lab metrics + overfitting + approve/monitor/modify/reject. |
| D | Brain trade plan + NO TRADE + calibrated confidence; execution modify SL/TP + execution lock; trading memory. |
| E | Exness connector (chosen method); analytics upgrade; mode/account banner; mobile pass. |
| F | Acceptance tests 1–17 from the brief and final implementation report. |

## 5. Needs from the owner (cannot be done by Claude)

- Confirm the OANDA token still works from Nigeria (prices on Overview) — acceptance test 1.
- For Exness: an Exness account (verified for the official API, or MT5 login for MetaTrader route).
- Real broker checks need the owner's own credentials entered in the app — Claude never types them.
