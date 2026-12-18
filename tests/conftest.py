import os
import pytest
import asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.pool import StaticPool
from sqlalchemy import event

os.environ.setdefault("TESTING", "True")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-pytest-only-32chars")

from app.main import app
from app.database import Base, get_db
from app.services import storage_service

SQLALCHEMY_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

# Setup SQLite test engine
engine = create_async_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool
)

TestingSessionLocal = async_sessionmaker(
    bind=engine,
    expire_on_commit=False
)

# Enforce foreign keys in SQLite test engine
@event.listens_for(engine.sync_engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


@pytest.fixture(scope="session", autouse=True)
def isolated_test_storage(tmp_path_factory):
    """Ensure tests never write uploaded files into the real local storage/ directory."""
    test_storage = tmp_path_factory.mktemp("sems_test_storage")
    orig_root = storage_service.LOCAL_STORAGE_ROOT
    storage_service.LOCAL_STORAGE_ROOT = test_storage
    yield test_storage
    storage_service.LOCAL_STORAGE_ROOT = orig_root

@pytest.fixture(scope="function", autouse=True)
async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

@pytest.fixture(scope="function")
async def db():
    async with TestingSessionLocal() as session:
        yield session

@pytest.fixture(scope="function")
async def client(db):
    async def override_get_db():
        yield db
        
    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
