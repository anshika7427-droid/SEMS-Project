from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.config import DATABASE_URL as CONFIG_DATABASE_URL, IS_VERCEL

# Determine project root using Path(__file__).resolve()
BASE_DIR = Path(__file__).resolve().parent.parent
DB_DIR = BASE_DIR / "data"
DB_PATH = DB_DIR / "database.db"


def _normalize_async_database_url(raw_url: str) -> tuple[str, dict, bool]:
    """
    Normalize a database URL for async SQLAlchemy usage.
    Returns (async_url, connect_args, is_sqlite).
    """
    url = (raw_url or "").strip()
    if not url:
        DB_DIR.mkdir(parents=True, exist_ok=True)
        return (
            f"sqlite+aiosqlite:///{DB_PATH.as_posix()}",
            {"check_same_thread": False},
            True,
        )

    if url.startswith("sqlite"):
        if url.startswith("sqlite:///") and not url.startswith("sqlite+aiosqlite:///"):
            url = url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
        if ":memory:" not in url:
            DB_DIR.mkdir(parents=True, exist_ok=True)
        return url, {"check_same_thread": False}, True

    # Normalize PostgreSQL schemes (Neon / Supabase / Heroku style)
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql+psycopg2://"):
        url = url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)

    parsed = urlparse(url)
    query_params = parse_qs(parsed.query, keep_blank_values=True)

    connect_args: dict = {
        # Disable prepared statement cache for PgBouncer / Supabase / Neon pooler compatibility
        "statement_cache_size": 0,
    }

    sslmode_vals = query_params.pop("sslmode", None)
    query_params.pop("channel_binding", None)
    query_params.pop("pgbouncer", None)
    if sslmode_vals:
        sslmode = sslmode_vals[0].lower()
        if sslmode in {"require", "verify-ca", "verify-full"}:
            connect_args["ssl"] = "require"
        elif sslmode == "disable":
            connect_args["ssl"] = False

    clean_query = urlencode(query_params, doseq=True)
    clean_url = urlunparse(parsed._replace(query=clean_query))
    return clean_url, connect_args, False


def get_sync_database_url(raw_url: str | None = None) -> str:
    """Return a synchronous database URL suitable for Alembic migrations and sync scripts."""
    url = (raw_url if raw_url is not None else CONFIG_DATABASE_URL).strip()
    if not url:
        DB_DIR.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{DB_PATH.as_posix()}"
    if url.startswith("sqlite+aiosqlite:///"):
        return url.replace("sqlite+aiosqlite:///", "sqlite:///", 1)
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif url.startswith("postgresql+asyncpg://"):
        url = url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
    else:
        return url

    parsed = urlparse(url)
    query_params = parse_qs(parsed.query, keep_blank_values=True)
    query_params.pop("pgbouncer", None)
    clean_query = urlencode(query_params, doseq=True)
    return urlunparse(parsed._replace(query=clean_query))


DATABASE_URL, _connect_args, IS_SQLITE = _normalize_async_database_url(CONFIG_DATABASE_URL)

if IS_SQLITE:
    engine = create_async_engine(
        DATABASE_URL,
        connect_args=_connect_args,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
else:
    engine_kwargs: dict = {
        "connect_args": _connect_args,
        "pool_pre_ping": True,
    }
    if IS_VERCEL:
        # NullPool avoids exhausting managed PostgreSQL connections across serverless instances
        engine_kwargs["poolclass"] = NullPool
    else:
        engine_kwargs["pool_size"] = 5
        engine_kwargs["max_overflow"] = 5
        engine_kwargs["pool_recycle"] = 300

    engine = create_async_engine(DATABASE_URL, **engine_kwargs)


SessionLocal = async_sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
    expire_on_commit=False,
    class_=AsyncSession,
)


class Base(DeclarativeBase):
    pass


# Dependency
async def get_db():
    async with SessionLocal() as db:
        try:
            yield db
        except Exception:
            await db.rollback()
            raise
