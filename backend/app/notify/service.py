"""Push alerts to the owner's phone/desktop (Web Push with VAPID; no paid service).

Each alert has a unique key; a key already in notification_log is never sent again, so repeated cycles,
retries or overlapping ticks cannot spam you. Dead subscriptions (HTTP 404/410) are removed.
"""
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Decision, NotificationLog, NotificationSettings, Position, PushSubscription
from app.trading import state as st
from app.trading.odds import odds_text

log = logging.getLogger("notify")
KINDS = ("trade_opened", "trade_closed", "risk_alerts", "ai_vetoes")
_sender = None  # tests replace this with a fake


def configured() -> bool:
    s = get_settings()
    return bool(s.vapid_public_key and s.vapid_private_key)


def settings_row(db: Session) -> NotificationSettings:
    return st._one(db, NotificationSettings, trade_opened=True, trade_closed=True, risk_alerts=True, ai_vetoes=False)


def _default_sender(sub: PushSubscription, payload: str) -> int:
    """Send one push. Returns the HTTP status (201 = delivered)."""
    from pywebpush import WebPushException, webpush
    s = get_settings()
    try:
        r = webpush({"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}, data=payload,
                    vapid_private_key=s.vapid_private_key, vapid_claims={"sub": s.vapid_subject}, ttl=3600, timeout=10)
        return getattr(r, "status_code", 201)
    except WebPushException as e:
        return getattr(e.response, "status_code", 500) if e.response is not None else 500


def send(db: Session, kind: str, key: str, title: str, body: str, url: str = "/trading") -> bool:
    """Send an alert once. Returns True if it was new (logged), even when no device is subscribed."""
    if kind not in KINDS or not getattr(settings_row(db), kind):
        return False
    db.add(NotificationLog(key=key[:200], kind=kind, title=title[:200], body=body[:1000]))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False  # already sent
    if not configured():
        return True
    payload = json.dumps({"title": title, "body": body, "url": url, "tag": kind})
    delivered = 0
    for sub in db.scalars(select(PushSubscription)).all():
        status = (_sender or _default_sender)(sub, payload)
        if status in (404, 410):
            db.delete(sub)  # the browser removed this subscription
        elif 200 <= status < 300:
            sub.last_ok_at, sub.failures = datetime.now(timezone.utc), 0
            delivered += 1
        else:
            sub.failures += 1
    entry = db.scalar(select(NotificationLog).where(NotificationLog.key == key[:200]))
    if entry:
        entry.delivered = delivered
    db.commit()
    return True


def _pair(i: str) -> str:
    return i.replace("_", "/")


def _where(p) -> str:
    """Which kind of money this trade used, in plain words."""
    from app.intel.plain import source_of_broker
    return {"paper": "Paper trade: pretend money", "practice": "Practice account: demo money",
            "real": "REAL MONEY"}[source_of_broker(p.broker)]


def _px(instrument: str, price) -> str:
    from app.market_data.instruments import CATALOGUE
    ins = CATALOGUE.get(instrument)
    return f"{float(price):.{ins.digits if ins else 5}f}"


def _signal_opened(db: Session, p: Position, d: Decision) -> int:
    """Signals only: everything needed to place the trade by hand."""
    from app.market_data.instruments import lots
    from app.trading.routes import SIGNAL_MAX_DRIFT, SIGNAL_VALID_MINUTES
    entry, stop = float(p.entry_price), float(p.stop)
    beyond = entry + abs(entry - stop) * SIGNAL_MAX_DRIFT * p.direction
    target = f", take profit {_px(p.instrument, p.target)}" if p.target is not None else ""
    body = (f"Entry about {_px(p.instrument, entry)}, stop loss {_px(p.instrument, stop)}{target}, "
            f"size {lots(p.instrument, p.units):.2f} lots (you could lose about ${float(p.risk_usd):,.2f} if the stop is hit). "
            f"Place it within {SIGNAL_VALID_MINUTES} minutes, and skip it if price is already past {_px(p.instrument, beyond)}.")
    if (odds := odds_text((d.proposal or {}).get("tested"))):
        body += f" {odds}"
    return send(db, "trade_opened", f"open:{p.id}",
                f"Signal: {'Buy' if p.direction == 1 else 'Sell'} {_pair(p.instrument)}", body[:600], url="/trading")


def _signal_closed(db: Session, p: Position, pnl: float, why: str) -> int:
    by_broker = (p.exit_reason or "").lower().startswith(("stop", "target"))
    tail = ("Your broker closes it on its own at the same stop or target." if by_broker else
            "If you took this trade and it's still open, close it at your broker now.")
    return send(db, "trade_closed", f"close:{p.id}",
                f"{_pair(p.instrument)} signal ended: {'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}",
                f"It ended because {why}. {tail}", url="/trading")


def after_cycle(db: Session, started_at: datetime) -> int:
    """Look at what happened in the last cycle and send the matching alerts."""
    n = 0
    since = started_at - timedelta(minutes=2)
    for d in db.scalars(select(Decision).where(Decision.created_at >= since)).all():
        if d.outcome == "approved" and d.position_id:
            p = db.scalar(select(Position).where(Position.id == d.position_id))
            if p and p.broker == "signals":
                n += _signal_opened(db, p, d)
            elif p:
                ex = (d.proposal or {}).get("explain") or {}
                where = _where(p)
                body = (f"{ex.get('meaning') or ''} If the stop is hit you could lose about ${float(p.risk_usd):,.2f}. "
                        f"({where})").strip()
                if (odds := odds_text((d.proposal or {}).get("tested"))):
                    body += f" {odds}"
                n += send(db, "trade_opened", f"open:{p.id}",
                          f"{'Bought' if p.direction == 1 else 'Sold'} {_pair(p.instrument)}", body[:400])
        elif d.outcome == "proposed":  # "Ask me first": a trade waits for the user's tap
            pr = d.proposal or {}
            entry = pr.get("entry_ref")
            body = (f"Entry about {_px(d.instrument, entry)}, stop loss {_px(d.instrument, pr.get('stop'))}"
                    + (f", take profit {_px(d.instrument, pr.get('target'))}" if pr.get("target") is not None else "")
                    + f", about ${float(pr.get('risk_usd') or 0):,.2f} at risk. Nothing is placed until you tap Approve. "
                    "It waits about 10 minutes.") if entry is not None else "Nothing is placed until you tap Approve."
            if (odds := odds_text(pr.get("tested"))):
                body += f" {odds}"
            n += send(db, "trade_opened", f"idea:{d.id}",
                      f"Approve or reject: {'Buy' if d.direction == 1 else 'Sell'} {_pair(d.instrument)}", body[:600])
        elif d.outcome in ("ai_rejected", "ai_wait"):
            n += send(db, "ai_vetoes", f"ai:{d.id}", f"AI blocked {_pair(d.instrument)} {d.strategy}",
                      (d.ai_record or {}).get("reasoning") or (d.ai_record or {}).get("error") or d.reason)
        elif d.outcome == "rejected" and any(c["name"] in ("Daily loss", "Weekly loss", "Drawdown") and not c["passed"] for c in d.checks):
            day = d.created_at.strftime("%Y-%m-%d")
            n += send(db, "risk_alerts", f"losslimit:{day}", "Loss limit reached",
                      "You've reached a loss limit, so no new trades will open for now. That's the safety net working.")
    recent = datetime.now(timezone.utc) - timedelta(hours=6)
    for p in db.scalars(select(Position).where(Position.status == "closed", Position.closed_at >= recent)).all():
        if p.exit_reason == "qa reset":
            continue
        pnl = float(p.pnl_usd or 0)
        from app.intel.explain import _exit_words
        if p.broker == "signals":
            n += _signal_closed(db, p, pnl, _exit_words(p.exit_reason))
            continue
        n += send(db, "trade_closed", f"close:{p.id}",
                  f"{_pair(p.instrument)} closed with a {'profit' if pnl > 0 else 'loss'} of ${abs(pnl):,.2f}",
                  f"It closed because {_exit_words(p.exit_reason)}. One trade says little on its own; "
                  f"open the Trading page for the full review. ({_where(p)})")
    for p in db.scalars(select(Position).where(Position.status == "open", Position.broker == "signals")).all():
        if p.initial_stop is not None and float(p.stop) != float(p.initial_stop):  # break-even or trailing move
            n += send(db, "trade_opened", f"sigstop:{p.id}:{float(p.stop)}",
                      f"Move your {_pair(p.instrument)} stop to {_px(p.instrument, p.stop)}",
                      f"The {'buy' if p.direction == 1 else 'sell'} signal is going well, so its stop loss moves to "
                      f"{_px(p.instrument, p.stop)} to protect it. If you took this trade, change the stop at your broker.")
    s = st.system_state(db)
    if s.reconcile_issues:
        h = hashlib.sha1("|".join(s.reconcile_issues).encode()).hexdigest()[:16]
        n += send(db, "risk_alerts", f"reconcile:{h}", "Broker records do not match",
                  s.reconcile_issues[0] + " New trades were switched off.")
    if s.broker_error:
        h = hashlib.sha1(s.broker_error.encode()).hexdigest()[:12]
        n += send(db, "risk_alerts", f"broker:{datetime.now(timezone.utc):%Y-%m-%d}:{h}", "Broker problem",
                  f"{s.broker_error} New trades are blocked until it is fixed.")
    return n
