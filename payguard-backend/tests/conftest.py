import os

# Point the app at the TEST database and a separate Redis database
# BEFORE the app is imported. load_dotenv() does not override variables
# that are already set, so these win over your .env file.
os.environ["DATABASE_URL"] = "postgresql+psycopg2://payguarduser:payguardpass@localhost:5432/payguard_test"
os.environ["REDIS_URL"] = "redis://localhost:6379/1"
os.environ["ADMIN_TOKEN"] = ""  # tests run with the write endpoints open unless a test sets a token

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import engine, SessionLocal
from app.models.models import Base, Account
from app.redis_client import redis_client
from app.main import app

# Safety checks: refuse to run against your real data
assert engine.url.database == "payguard_test", "Tests must use the test database"
assert redis_client.connection_pool.connection_kwargs.get("db") == 1, "Tests must use Redis db 1"


@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Create all tables in the test database once per test run."""
    Base.metadata.create_all(engine)
    yield


@pytest.fixture(autouse=True)
def clean_state():
    """Before every test: empty all tables, clear Redis, add two accounts (ids 1 and 2)."""
    with engine.begin() as conn:
        conn.execute(text(
            "TRUNCATE TABLE webhook_events, ledger_entries, transactions, accounts "
            "RESTART IDENTITY CASCADE"
        ))
    redis_client.flushdb()

    session = SessionLocal()
    session.add_all([
        Account(name="Customer A", account_type="customer"),
        Account(name="Merchant B", account_type="merchant"),
    ])
    session.commit()
    session.close()
    yield


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()