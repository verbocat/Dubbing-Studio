from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_Session: sessionmaker | None = None


def get_engine():
    global _engine, _Session
    if _engine is None:
        url = get_settings().database_url
        if url.startswith("sqlite"):
            kw = {"connect_args": {"check_same_thread": False, "timeout": 30}}
        else:
            kw = {"pool_pre_ping": True}
        _engine = create_engine(url, **kw)
        if url.startswith("sqlite"):

            @event.listens_for(_engine, "connect")
            def _pragma(dbapi, _):
                c = dbapi.cursor()
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA foreign_keys=ON")
                c.execute("PRAGMA busy_timeout=30000")
                c.close()

        _Session = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def reset_engine() -> None:
    global _engine, _Session
    if _engine is not None:
        _engine.dispose()
    _engine, _Session = None, None


def SessionLocal() -> Session:
    get_engine()
    assert _Session is not None
    return _Session()


_tls = threading.local()


@contextmanager
def bound_session() -> Iterator[Session]:
    """One session per pipeline step, shared by every session_scope() call in this thread.
    Avoids SQLite write-lock self-deadlock (a second connection waiting on our own open transaction)."""
    s = SessionLocal()
    _tls.s = s
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        _tls.s = None
        s.close()


@contextmanager
def share_session(db: Session) -> Iterator[Session]:
    """Let session_scope() calls in this thread (the connector call log, the budget check) use this open session.
    A request that has already written something holds SQLite's write lock: a second connection would wait for it
    (busy timeout) before it could log a call. Does nothing when a session is already shared."""
    if getattr(_tls, "s", None) is not None:
        yield db
        return
    _tls.s = db
    try:
        yield db
    finally:
        _tls.s = None


@contextmanager
def session_scope() -> Iterator[Session]:
    cur = getattr(_tls, "s", None)
    if cur is not None:
        yield cur
        return
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def init_db() -> None:
    from app import models  # noqa: F401  (register tables)

    eng = get_engine()
    Base.metadata.create_all(eng)
    _add_missing_columns(eng)


def _add_missing_columns(eng) -> None:
    """create_all only makes new tables. A database made by an older version gets the columns added since, so no manual step is needed."""
    from sqlalchemy import inspect, text

    insp = inspect(eng)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have or col.primary_key:
                continue
            dflt = ""
            d = col.default.arg if col.default is not None and not col.default.is_callable else None
            if d is not None:
                dflt = f" DEFAULT {int(d) if isinstance(d, bool) else d!r}" if isinstance(d, (bool, int, float, str)) else ""
            elif col.default is not None and col.default.is_callable and not col.nullable:
                dflt = " DEFAULT '{}'" if "JSON" in str(col.type).upper() else ""
            null = "" if col.nullable else " NOT NULL"
            if not col.nullable and not dflt:
                null = ""  # no safe default to give existing rows: leave it nullable rather than fail the start
            with eng.begin() as conn:
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col.type.compile(eng.dialect)}{null}{dflt}'))
