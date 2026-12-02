"""Engine and session configuration (SQLAlchemy).

Foundation for the modular monolith database layer
(`docs/09_Migration_Analysis.md` §4). PostgreSQL (Supabase) is the
documented production database (`docs/05_Database_Design.md` §3); the
default local URL is a gitignored SQLite file for development only.
"""

from fastapi import Request
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings


def create_engine_from_settings(settings: Settings) -> Engine:
    database_url = settings.sqlalchemy_database_url
    connect_args = {}
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        connect_args["check_same_thread"] = False
    engine = create_engine(
        database_url,
        connect_args=connect_args,
        pool_pre_ping=not is_sqlite,
    )
    if is_sqlite and settings.sqlite_explicit_transactions:
        # pysqlite does not begin transactions for SAVEPOINT reliably with
        # its default isolation handling. This opt-in mode is used by the
        # isolated Job Discovery concurrency tests. It is off by default so
        # unrelated domains retain normal SQLite behaviour. PostgreSQL uses
        # its native transaction and row locks and never enters this branch.
        @event.listens_for(engine, "connect")
        def _sqlite_autocommit(dbapi_connection, _record):
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=30000")
            finally:
                cursor.close()

        @event.listens_for(engine, "begin")
        def _sqlite_begin(connection):
            connection.exec_driver_sql("BEGIN")
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db(request: Request):
    """FastAPI dependency yielding a database session for a request."""
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    with session_factory() as session:
        yield session
