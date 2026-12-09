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

    Base.metadata.create_all(get_engine())
