"""One place to find a strategy by key: the 7 built-in ones, plus approved methods learned from videos.

Custom keys look like "custom_<id>". A custom method is only returned while it is approved, so a draft
or discarded method can never be tested, switched on or traded. Its version ("c<n>") changes on every
edit, and deployments only run when the version matches the Lab run they came from.
"""
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CustomStrategy
from app.strategies.base import Strategy
from app.strategies.library import STRATEGIES
from app.strategies.rules import Recipe, RuleStrategy

PREFIX = "custom_"


def custom_id(key: str) -> int | None:
    if key.startswith(PREFIX) and key[len(PREFIX):].isdigit():
        return int(key[len(PREFIX):])
    return None


def build(row: CustomStrategy) -> RuleStrategy | None:
    try:
        recipe = Recipe.model_validate(row.rules)
    except ValidationError:
        return None
    desc = row.summary or f"Learned from {row.source_url}"
    return RuleStrategy(f"{PREFIX}{row.id}", row.name, f"c{row.version}", desc, recipe)


def get(db: Session, key: str) -> Strategy | None:
    if key in STRATEGIES:
        return STRATEGIES[key]
    cid = custom_id(key)
    if cid is None:
        return None
    row = db.scalar(select(CustomStrategy).where(CustomStrategy.id == cid))
    if row is None or row.status != "approved":
        return None
    return build(row)


def all_for_lab(db: Session) -> list[Strategy]:
    rows = db.scalars(select(CustomStrategy).where(CustomStrategy.status == "approved").order_by(CustomStrategy.id)).all()
    return list(STRATEGIES.values()) + [s for s in (build(r) for r in rows) if s is not None]


def name_of(db: Session, key: str) -> str:
    if key in STRATEGIES:
        return STRATEGIES[key].name
    cid = custom_id(key)
    row = db.scalar(select(CustomStrategy).where(CustomStrategy.id == cid)) if cid is not None else None
    return row.name if row else key


def names(db: Session) -> dict[str, str]:
    out = {k: s.name for k, s in STRATEGIES.items()}
    for r in db.scalars(select(CustomStrategy)).all():
        out[f"{PREFIX}{r.id}"] = r.name
    return out
