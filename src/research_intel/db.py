from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

_engine: Engine | None = None
_SessionFactory: sessionmaker[Session] | None = None


def init_engine(database_url: str) -> Engine:
    global _engine, _SessionFactory
    # connect_timeout: fail fast and loudly on network trouble instead of
    # hanging indefinitely (observed WSL2/localhost-forwarding flakiness in
    # local dev, see README.md).
    _engine = create_engine(database_url, future=True, connect_args={"connect_timeout": 10})
    _SessionFactory = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        raise RuntimeError("Engine not initialized — call init_engine(database_url) first")
    return _engine


def sessionmaker_for(engine: Engine) -> sessionmaker[Session]:
    """Returns the process-wide sessionmaker bound to `engine`. `engine` must
    be the same instance returned by init_engine. The process supports one
    engine; the parameter keeps the dependency explicit for testability."""
    if _SessionFactory is None or _engine is not engine:
        raise RuntimeError("Engine not initialized — call init_engine(database_url) first")
    return _SessionFactory


@contextmanager
def session_scope() -> Iterator[Session]:
    """One transaction per block. Staging, normalization, and failure marking
    use separate, non-nested scopes so raw input survives downstream failures."""
    if _SessionFactory is None:
        raise RuntimeError("Engine not initialized — call init_engine(database_url) first")
    session = _SessionFactory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
