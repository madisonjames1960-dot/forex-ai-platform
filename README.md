# Forex AI Platform

AI-assisted Forex market intelligence with independent risk controls.
**Current state: Phase 6 (OANDA practice broker). It can place simulated trades or real DEMO orders on an OANDA practice account. No real-money orders are possible.**

- `backend/` — Python 3.12, FastAPI, PostgreSQL (SQLAlchemy + Alembic)
- `frontend/` — Next.js, TypeScript, Tailwind, TradingView Lightweight Charts
- `HANDOFF.md` — build status and what comes next

Hosting (all free tiers): **Vercel** (website `forex-ai` + backend `forex-ai-api`) + **Neon** (database, added in Vercel Storage)
+ **cron-job.org** (calls the backend every 5 minutes). The website installs on a phone as an app with push alerts.

---

## 1. Get an OANDA practice account (free, real prices)

1. Sign up for a **practice (demo)** account at oanda.com.
2. In the account area open **Manage API Access** and generate a token. Copy it. Treat it like a password.
3. Note your **account ID** (looks like `101-004-1234567-001`).

If OANDA will not open an account for you, stop here and tell your developer: the code is built so a cTrader adapter can be added without changing the rest.

## 1b. Get a free economic calendar key

1. Go to financecalendar.com/api and request a **Free Developer** key (no card; approval needed).
2. Put it in `FINANCE_CALENDAR_API_KEY` on the backend.

The free plan is for personal use. It allows 10 calls a day and 100 a month, covering 7 days ahead.
The app uses 3 calls per refresh, refreshes once a day, counts every call, and waits an hour after a failure.
If you ever sell this platform to customers, that needs a paid calendar plan.

## 2. Run it on your Windows PC (no Docker needed)

Install Python 3.12, Node.js 20+, and PostgreSQL 16 (or use a free Neon database, see step 3).

**Backend** (in PowerShell, one line at a time):

```
cd backend
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Open `backend\.env` and fill in `DATABASE_URL`, `JWT_SECRET`, `OWNER_SETUP_KEY`, `OANDA_API_TOKEN`, `OANDA_ACCOUNT_ID`.
Make a JWT secret with: `python -c "import secrets; print(secrets.token_urlsafe(48))"`

```
alembic upgrade head
uvicorn app.main:app --port 8000
```

API docs (development only): http://localhost:8000/api/docs

**Frontend** (new PowerShell window):

```
cd frontend
copy .env.example .env.local
npm install
npm run dev
```

Open http://localhost:3000 → **Create the owner account** (you need your `OWNER_SETUP_KEY`) → Settings → **Test connection**.

**Run the tests** (needs an empty test database, never your real one):

```
set TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/forex_test
python -m pytest -q
```

## 3. Put it online (free, Vercel)

Two Vercel projects deploy from this GitHub repo on every push:
- **forex-ai-api**: Root Directory `backend` (FastAPI, 300 s function time, see `backend/vercel.json`).
- **forex-ai**: Root Directory `frontend` (Next.js). Env `API_ORIGIN` = the forex-ai-api address. The website
  forwards every `/api/...` call to the backend, so the browser only ever talks to one address.

Owner steps: Vercel → Storage → create a free **Neon** database and connect it to `forex-ai-api` (this sets
`DATABASE_URL`), then redeploy. Add your OANDA, Gemini and calendar keys in forex-ai-api → Settings →
Environment Variables. Create a free **cron-job.org** job: every 5 minutes, POST `https://<api>/api/cron/tick`
with header `Authorization: Bearer <CRON_SECRET>`. After creating your owner account, **delete `OWNER_SETUP_KEY`**
in forex-ai-api's settings. The full list of settings is in `HANDOFF.md`.

`render.yaml` is the older Render setup and is no longer used.

### Free plan limits (important)
- Vercel runs the backend only when it is called. The cron-job.org job wakes it every 5 minutes to run one
  trading check and move Lab jobs along. With the Lab page open, jobs move faster.
- Checks every 5 minutes are fine for practice trading on 1-hour candles. Before any live trading, move to an
  always-on server. You can still run `python -m app.trading.runner` on your PC for checks every minute.
- Vercel Hobby (free) is for personal use. Before selling this, move to a paid plan.

## What Phase 2 adds
- **Intelligence** page: every major pair checked on Daily, 4-hour and 1-hour (trend, market structure, ADX regime,
  RSI, MACD, ATR, volatility, support/resistance), a "Suitable / Caution / Stand aside" verdict with reasons,
  and untested setup ideas (trend pullback, breakout, range reversion) with evidence and an invalidation level.
- **Pair page**: EMA 20/50 and support/resistance on the chart, analysis table, trade-condition checks.
- **Calendar** page: high-impact events for the next 7 days. Pairs stand aside 30 minutes either side.
- Setup ideas are not trade signals. They become testable strategies in Phase 3 (backtesting).

## What Phase 3 adds (Strategy Lab)
1. **Lab → Download history**: pick pairs and years. Candles come from OANDA with the real spread of each hour.
   Runs in the background; you can leave the page. Re-running only fetches new candles.
2. **Lab → Start test**: pick strategies and pairs. Each strategy is tuned on the first 70% of history and
   judged on the last 30% it never saw, plus walk-forward testing, a stability check and a higher-costs check.
3. Verdicts: **Promising** (passed every check, may go to paper trading), **Weak**, **Rejected**, **Not enough trades**.
   Nothing is ever called profitable. Tap a result for the full report (equity curve, trades, sessions, years).

On Vercel, long jobs run in small slices: while the Lab page is open it moves them along, and the 5-minute
scheduler continues them when it is closed. Finished work is saved after each slice. To run jobs on your PC
instead, run `python -m app.jobs.worker` with the same `DATABASE_URL`.

## What Phase 4 adds (risk engine + paper trading)
1. **Trading → Start paper trading.** Then switch on strategies. Only strategy/pair pairs whose latest Lab verdict
   is **Promising** can be switched on.
2. **Start the runner on your PC** (optional on Vercel: it checks every minute instead of every 5 minutes):
   ```
   cd backend
   .venv\Scripts\activate
   python -m app.trading.runner
   ```
   It uses the same `.env` (DATABASE_URL = your Neon database, OANDA token, calendar key). It checks every minute.
   You can stop it with Ctrl+C and start it again at any time: open trades are picked up again and no order is
   ever placed twice.
3. Every signal goes through the **risk engine** (Settings → Risk limits): risk per trade, daily / weekly loss,
   drawdown, open positions, currency exposure, spread, news, sessions, stop and reward:risk, margin, and the
   emergency stop. The risk engine sizes every trade itself. Every decision, approved or rejected with the reason,
   is in the **Decision journal**.
4. **Emergency stop** is on every screen. After releasing it, new trades stay off until you switch them on.
5. **Analytics** shows simulated results by strategy, pair, session and exit, and which risk rules block trades most.

Run paper trading for weeks (at least 30 closed trades) and compare it with the Lab report before going further.

## What Phase 5 adds (AI)
1. Get a free key in Google AI Studio and set `GEMINI_API_KEY` on the backend (and in `backend/.env` for the runner).
   `GEMINI_MODEL` defaults to `gemini-3.1-flash-lite`; change it if Google retires that model or it is not on your
   free tier. `AI_DAILY_CALL_LIMIT` (default 200) is the platform's own daily cap. Settings → AI → **Test AI connection**.
2. **AI review per strategy** (Trading page): `off`, `advisory` (the AI's opinion is recorded, it does not block) or
   `veto` (the trade only goes ahead if the AI says APPROVE; any error or unclear answer means WAIT).
   The AI is asked only after the risk engine approves, and it can only block or delay a trade. It cannot change
   price, size, stop, target or risk limits. Its reasoning, evidence, invalidation and confidence are in the journal.
3. **Assistant** page: ask questions in plain English; answers come from your platform data through read-only tools,
   with "Data used" shown under each answer. Buttons and commands (`/status`, `/account`, `/positions`, `/pause`,
   `/stop`, `/help`) work without any AI key. The assistant can only pause new trades or switch on the emergency stop.
4. **Analytics → Research report**: findings calculated from your data (weak sessions/pairs, paper results below the
   Lab, costs, what blocks trades). The AI only writes the summary. Nothing changes automatically.

## What Phase 6 adds (OANDA practice broker)
1. Your OANDA account must be a **practice** account in **USD**, with `OANDA_ENVIRONMENT=practice`.
   A live environment is refused in this version.
2. Close any trades you opened by hand in the OANDA practice account, and close all platform positions.
3. **Trading → Broker → OANDA practice.** New trades stay off; switch them on when you are ready.
4. Approved trades are sent to OANDA as market orders with the stop-loss and take-profit attached, so OANDA
   holds them even if your PC or the runner is off. Entry price, units and profit/loss are taken from OANDA's
   own confirmation, never assumed.
5. Every cycle compares OANDA's open trades with the platform:
   - trades OANDA closed (stop or target hit) are recorded with OANDA's real price and P/L;
   - an order that reached OANDA but was not saved (crash or timeout) is found by its ID and adopted;
   - any trade the platform cannot explain (for example, opened by hand) switches new trades OFF and shows a red alert.
6. If OANDA cannot be reached, the risk engine blocks new trades until it is healthy again.

## Safety design (applies to every phase)
- Default mode is **analysis only**. Live trading is impossible until Phase 7 and can only be switched on from Settings, never from chat.
- No fake data: if the provider is not connected or fails, the app says so. Stored candles are shown only with a clear "not live" label.
- Broker tokens live only in server environment variables. They are never sent to the browser, logs, or AI prompts.
