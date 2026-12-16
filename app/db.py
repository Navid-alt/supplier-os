from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# registers the listeners that delete raw files of transactions that
# never commit (app.rawstore.discard_unless_committed)
import app.rawstore  # noqa: F401,E402
from app.config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_recycle=settings.db_pool_recycle,
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """FastAPI dependency."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """A worker/job session that is always closed. Transaction boundaries
    stay explicit at the call site (commit/rollback are NOT implied):
    several jobs deliberately commit more than once (claim before SMTP,
    LLM audit rows before payload)."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
