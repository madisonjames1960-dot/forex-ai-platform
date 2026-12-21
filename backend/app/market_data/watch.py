"""The signed-in user's instruments: what they chose in Settings, limited to what the platform can price."""
from sqlalchemy.orm import Session

from app.market_data.instruments import ALL, CATALOGUE, MAJORS


def chosen(db: Session) -> list[str]:
    from app.trading import state as st
    rs = st.risk_settings(db)
    lst = [i for i in (rs.enabled_instruments or MAJORS) if i in CATALOGUE]
    return lst or list(MAJORS)


def enabled(db: Session) -> list[str]:
    """Chosen AND priced by the platform's data account (keeps catalogue order)."""
    from app.market_data.service import broker_feed, priced_instruments
    have = set(priced_instruments()) | set(broker_feed(db)[1])
    mine = set(chosen(db))
    out = [i for i in ALL if i in mine and i in have]
    return out or [i for i in MAJORS if i in have] or list(MAJORS)
