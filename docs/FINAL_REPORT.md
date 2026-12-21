# Forex AI — final report (Phase F)

Date: 21 December 2026 · Live version: commit `1bf4991` (forexai.site + forex-ai-api.vercel.app, both READY)
Checked against the 12 requirements in `docs/UPGRADE_AUDIT_AND_PLAN.md`, section 3.

**Status meanings:**
- **Done + tested** means automated tests cover it. The full backend suite is 392 passed, and the website build passes.
- **Not tested live** means it has never run against the real outside service. Fakes stand in for that service in the tests.

## Summary

| # | Requirement | Status |
|---|---|---|
| 1 | Instruments and broker discovery | Done + tested |
| 2 | Sizing from each broker's contract specs | Done + tested |
| 3 | Risk upgrades | Done + tested |
| 4 | Analysis on every timeframe, M1 to W1 | Done + tested |
| 5 | Lab metrics and overfitting checks | Done + tested |
| 6 | Trade plan and NO TRADE | Done + tested |
| 7 | Execution: modify SL/TP, plus the lock | Done + tested |
| 8 | Analytics kept apart by source | Done + tested |
| 9 | Trading memory | Done + tested |
| 10 | Password change | Done + tested |
| 11 | Exness | Built and tested against a fake. **Not tested live** |
| 12 | Mode banner | Done + tested |

## 1. Instruments and broker discovery
- **What works:** each broker lists its own tradeable symbols, and every pair in the catalogue can be analysed. Exness names such as `EURUSDm` are mapped automatically.
- **Tested:** symbol mapping, plus refusing pairs the broker doesn't offer.
- **Not tested live:** the symbol lists from real MetaApi, cTrader and Exness accounts.

## 2. Spec-based sizing
- **What works:** lot size comes from the broker's contract size, step and minimum. Sizes are always rounded down, never up. If the risk fits in less than the minimum lot, the trade is refused.
- **Tested:** the rounding, the minimum, and how specs are read for each broker.

## 3. Risk upgrades
- **What works:** the plain-code risk engine sets the per-trade risk, daily loss stop, maximum open trades, spread and news blocks, and emergency stop.
- **Safety:** the AI cannot change risk settings, and cannot override the engine.
- **Tested:** every block, plus the rule that the AI has no write access to risk.

## 4. M1–W1 analysis
- **What works:** the chart and analysis cover M1 to W, with the daily, 4-hour and 1-hour bias shown together.
- **Tested:** indicators, structure, zones and timeframe alignment.

## 5. Lab metrics and overfitting
- **What works:** strategies are judged on walk-forward and out-of-sample results only. The verdict is promising, weak, rejected or too few trades.
- **Safety:** in-sample results are never called profitable.
- **Tested:** the verdict rules and the split between training and unseen prices.

## 6. Brain plan / NO TRADE
- **What works:** every trade gets a plan with a verdict:
  - **TRADE**
  - **PRACTICE ONLY**
  - **NO TRADE**
  - **YOUR CHOICE**, when you have switched on "real money before proof"
- **Confidence:** comes only from Lab results on unseen prices, using a Wilson range.
- **Blocks:** real money is blocked unless the strategy has proven an edge, or you have switched on the real-money-before-proof option with your password and the words "MY RISK".
- **Tested:** `test_plan.py`, `test_live.py`.

## 7. Execution modify SL/TP + lock
- **What works:**
  - A database lock stops two trades from opening at the same time.
  - Order ids are stable, so a retry never doubles a trade.
- **Stop moves:** the AI can only suggest moving a stop to less risk. You tap Approve, and plain code checks it again under the lock. Suggestions expire after 30 minutes.
- **Tested:** `test_stops.py`, lock tests, and reconciliation tests.

## 8. Analytics
- **What works:** results are never mixed across backtest, paper, demo, real and signals. They can be grouped by week, month, session or timeframe, with best and worst trades. A comparison shows tested results against live results.
- **Tested:** `test_analytics.py`.

## 9. Trading memory
- **What works:** each trade records the market type, session, plan and exit quality when it opens and when it closes. The AI tutor reads this through `get_trade_memory`. It contains real closed trades only.
- **Tested:** memory capture and the tutor tools.

## 10. Password change
- **What works:** you can change your password in Settings. The current password is required, and other sessions are signed out.
- **Tested:** auth tests.

## 11. Exness
- **What is built:** the Exness Trader API is fully wired:
  - signed requests
  - finding your account's server
  - opening trades with a stop attached (or closing the trade if the stop fails)
  - closing all or part of a trade, and moving the stop
  - syncing closed trades
- **Security:** the key is stored encrypted, like your other brokers.
- **Tested:** 10 tests against a fake Exness server that checks every signature.
- **NOT tested live:** it has never been run with your real Exness key. Do not trust it with money until it is tested on a demo account first. Exness's API has no demo or real flag, so the account you connect decides which one it is. Some regions may need a different Exness gateway address.

## 12. Mode banner
- **What works:** a banner on every screen shows paper, demo, real money or signals only, and whether trading is on.
- **Tested:** banner states.

## Added on request (not in the 12)
- **Your own strategies:** three ways to add one:
  - a YouTube video (now saved even when the AI is busy, with a Try again button)
  - your own words
  - a .txt, .md or .pdf file
- **Chart view:** you can see any strategy on a pair's chart as Buy/Sell arrows.
- **Trading:** still needs your Approve plus a "promising" Lab result.
- **AI tutor:** can list your strategies and say where they last played out.

## What has never been tested against the real service
- **Exness:** real key, any account.
- **MetaApi (MT4/MT5):** real money.
- **cTrader:** real money.
- **Capital.com:** real money.
- **OANDA:** live (real) account. Practice is used.
- **Gemini video, text and PDF reading:** on the live site. Google's free tier is often busy, and the app now uses backup models and lets you Try again.
- **Gemini web search news:** needs Gemini's paid tier.

## Safety rules still in force
- Real-money trading stays off until you switch it on yourself.
- A chat message can never place a real-money trade.
- No broker is ever asked for withdrawal permission.
- Keys are stored encrypted and never written in chat.
- The AI cannot change risk settings or turn on live trading.
