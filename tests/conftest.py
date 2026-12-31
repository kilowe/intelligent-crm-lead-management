import os

os.environ.setdefault("OPERATOR_API_KEY", "test-operator-key")
os.environ["CRM_BACKEND"] = "mock"
ADMIN_URL = os.environ.get("TEST_ADMIN_URL", "postgresql+psycopg://leads:leads@127.0.0.1:5432/leads")
os.environ["DATABASE_URL"] = ADMIN_URL.rsplit("/", 1)[0] + "/leads_test"

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.config import Settings, get_settings
from app.db import get_engine
from app.main import app
from app.models import Base

TABLES = ", ".join(table.name for table in Base.metadata.sorted_tables)


@pytest.fixture(scope="session")
def engine():
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text("DROP DATABASE IF EXISTS leads_test WITH (FORCE)"))
        connection.execute(text("CREATE DATABASE leads_test"))
    command.upgrade(Config("alembic.ini"), "head")
    yield get_engine()
    get_engine().dispose()
    with admin.connect() as connection:
        connection.execute(text("DROP DATABASE leads_test WITH (FORCE)"))


@pytest.fixture
def db(engine):
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY"))
    return engine


@pytest.fixture
def api(db):
    with TestClient(app, headers={"X-API-Key": os.environ["OPERATOR_API_KEY"]}) as client:
        yield client


@pytest.fixture
def settings() -> Settings:
    """No waiting between attempts."""
    return get_settings().model_copy(update={"sync_backoff_seconds": 0.0})


@pytest.fixture
def lead():
    """A clean HOT lead; keyword arguments replace fields."""

    def make(**changes) -> dict:
        return {
            "lead_id": "T-0001",
            "submitted_at": "2026-12-01T09:00:00+01:00",
            "first_name": "Mira",
            "last_name": "Costa",
            "email": "mira@oakmere.example.com",
            "company_name": "Oakmere",
            "company_domain": "oakmere.example.com",
            "country": "DE",
            "team_size": 80,
            "product_interest": "analytics",
            "message": "What is the pricing?",
            "source": "referral",
            "requested_demo": True,
            "consent_to_processing": True,
        } | changes

    return make
