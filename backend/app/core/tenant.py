"""Keeps each user's data apart.

Tables that belong to one user have a `user_id` column (the `Owned` mixin). The signed-in user's id is
stored on the database session (`db.info["user_id"]`) by `get_current_user`, by the scheduler for each
user it runs, and by the job worker for each job. While it is set:
- every ORM SELECT / UPDATE / DELETE on an owned table only sees that user's rows, and
- every new owned row gets that user's id.
Without a user on the session (system work: the scheduler choosing whose turn it is, the job queue picking
the next job), nothing is filtered, and creating an owned row fails, so data can never be saved ownerless.
"""
from contextlib import contextmanager

from sqlalchemy import ForeignKey, Integer, event
from sqlalchemy.orm import Mapped, Session, mapped_column, with_loader_criteria

KEY = "user_id"


class Owned:
    """Mixin for tables whose rows belong to one user."""
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)


def current_user_id(db: Session) -> int | None:
    return db.info.get(KEY)


def bind(db: Session, user_id: int | None) -> None:
    db.info[KEY] = user_id


@contextmanager
def as_user(db: Session, user_id: int):
    """Run a block as one user, then put back whatever was there before."""
    before = db.info.get(KEY)
    db.info[KEY] = user_id
    try:
        yield db
    finally:
        db.info[KEY] = before


class NoUserError(RuntimeError):
    pass


@event.listens_for(Session, "do_orm_execute")
def _only_this_users_rows(state):
    uid = state.session.info.get(KEY)
    if uid is None or state.execution_options.get("all_users", False):
        return
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(
            with_loader_criteria(Owned, lambda cls: cls.user_id == uid, include_aliases=True))


@event.listens_for(Session, "before_flush")
def _stamp_owner(session, flush_context, instances):
    uid = session.info.get(KEY)
    for obj in session.new:
        if isinstance(obj, Owned) and getattr(obj, "user_id", None) is None:
            if uid is None:
                raise NoUserError(f"{type(obj).__name__} saved without a user. This is a bug.")
            obj.user_id = uid
