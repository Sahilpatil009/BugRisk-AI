from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(
    settings.database_url,
    connect_args=connect_args,
    pool_pre_ping=True,
    skip_autocommit_rollback=settings.database_url.startswith("postgresql"),
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

# Share the pool and its stale-connection check, while skipping transaction
# setup on the prediction endpoint's read-only identity lookup.
prediction_read_engine = (
    engine.execution_options(isolation_level="AUTOCOMMIT")
    if engine.dialect.name == "postgresql"
    else engine
)


def get_db() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
