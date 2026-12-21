"""Broker instrument discovery: what each broker really offers and its contract specifications.

Specs come from the broker (OANDA /instruments, MetaTrader symbol specification via MetaApi, cTrader symbol by id)
and are stored in broker_instruments (refreshed at most once a day). The risk engine sizes trades with them.
Nothing is assumed: an instrument the broker didn't list is 'not offered' — BTC_USD in particular only appears
when the broker lists it."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import BrokerInstrument
from app.market_data.instruments import ALL, CATALOGUE, MAJORS
from app.risk.engine import Spec

REFRESH = timedelta(hours=24)
SERVER_KEY = "server:oanda"


def oanda_specs(rows: list[dict], wanted: list[str]) -> dict:
    by = {r.get("name"): r for r in rows}
    out = {}
    for inst in wanted:
        r = by.get(inst)
        if not r:
            out[inst] = {"available": False}
            continue
        prec = int(r.get("tradeUnitsPrecision", 0) or 0)
        out[inst] = {"available": True, "broker_symbol": inst, "kind": r.get("type"),
                     "min_units": float(r.get("minimumTradeSize", 1) or 1), "unit_step": 10 ** -prec,
                     "max_units": float(r["maximumOrderUnits"]) if r.get("maximumOrderUnits") else None,
                     "pip": 10 ** int(r.get("pipLocation", -4)), "digits": int(r.get("displayPrecision", 5)),
                     "margin_rate": float(r.get("marginRate", 0) or 0) or None,
                     "swap_long": (r.get("financing") or {}).get("longRate"),
                     "swap_short": (r.get("financing") or {}).get("shortRate"), "source": "OANDA"}
    return out


def _store(db: Session, key: str, specs: dict) -> None:
    now = datetime.now(timezone.utc)
    for inst, sp in specs.items():
        row = {"broker_key": key, "instrument": inst, "broker_symbol": sp.get("broker_symbol"),
               "available": bool(sp.get("available")), "specs": sp, "refreshed_at": now}
        db.execute(pg_insert(BrokerInstrument).values(**row).on_conflict_do_update(
            index_elements=["broker_key", "instrument"], set_={k: v for k, v in row.items() if k not in ("broker_key", "instrument")}))
    db.commit()


def stored(db: Session, key: str) -> dict[str, BrokerInstrument]:
    return {r.instrument: r for r in db.scalars(select(BrokerInstrument).where(BrokerInstrument.broker_key == key))}


def _fresh(rows: dict) -> bool:
    if not rows:
        return False
    oldest = min(r.refreshed_at for r in rows.values())
    return datetime.now(timezone.utc) - oldest < REFRESH


def discover_server(db: Session, force: bool = False) -> dict[str, BrokerInstrument]:
    """The platform's own OANDA data account: which catalogue instruments it can price and trade."""
    rows = stored(db, SERVER_KEY)
    if _fresh(rows) and not force:
        return rows
    from app.market_data.service import get_adapter
    ad = get_adapter()
    if not hasattr(ad, "get_instruments"):
        return rows
    try:
        _store(db, SERVER_KEY, oanda_specs(ad.get_instruments(), ALL))
    except Exception:  # keep what we had; the price service falls back to majors
        db.rollback()
        return rows
    return stored(db, SERVER_KEY)


def server_instruments(db: Session) -> list[str]:
    """Instruments whose live prices the platform can fetch. Majors if discovery has never worked."""
    try:
        rows = discover_server(db)
    except Exception:
        db.rollback()
        rows = {}
    avail = [i for i in ALL if i in rows and rows[i].available]
    return avail or list(MAJORS)


def discover_account(db: Session, account_id: int, broker, force: bool = False) -> dict[str, BrokerInstrument]:
    key = f"account:{account_id}"
    rows = stored(db, key)
    if _fresh(rows) and not force:
        return rows
    if not hasattr(broker, "instrument_specs"):
        return rows
    _store(db, key, broker.instrument_specs(ALL))
    return stored(db, key)


def engine_spec(row: BrokerInstrument | None, instrument: str, broker_label: str = "your broker") -> Spec:
    """Turn stored specs into the risk engine's Spec. Unknown = catalogue defaults for paper/OANDA units."""
    if row is None:
        if CATALOGUE.get(instrument) and CATALOGUE[instrument].broker_dependent:
            return Spec(available=False, note=f"{instrument.replace('_', '/')} is only traded where the broker lists it, "
                                              "and this broker's list hasn't been read yet.")
        return Spec()
    sp = row.specs or {}
    if not row.available:
        return Spec(available=False, note=f"{broker_label} does not offer {instrument.replace('_', '/')}.")
    return Spec(min_units=float(sp.get("min_units") or 1), unit_step=float(sp.get("unit_step") or 1),
                max_units=float(sp["max_units"]) if sp.get("max_units") else None)


def spec_for(db: Session, instrument: str) -> Spec:
    """Spec for the account that would place the trade: the user's active broker account, else the platform's
    data account (paper trading). Reads the broker's list at most once a day."""
    from app.brokers import service as brokers
    from app.trading import state as st
    if st.system_state(db).broker == "signals":
        # Signals are placed by hand at the user's own broker: sizes in 0.01-lot steps, as most brokers take them.
        ins = CATALOGUE.get(instrument)
        lot = ins.contract_size if ins else 100000
        return Spec(min_units=lot * 0.01, unit_step=lot * 0.01)
    acct = brokers.active_account(db)
    if acct is None:
        rows = stored(db, SERVER_KEY)
        return engine_spec(rows.get(instrument), instrument, "The data account") if rows else engine_spec(None, instrument)
    rows = stored(db, f"account:{acct.id}")
    if not _fresh(rows):
        try:
            rows = discover_account(db, acct.id, brokers.broker_for_account(db, acct))
        except Exception:
            db.rollback()
    return engine_spec(rows.get(instrument), instrument, acct.label or "Your broker")
