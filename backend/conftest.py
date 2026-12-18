import os
import uuid
from urllib.parse import quote

import psycopg
import pytest

import db

TEST_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture
def pg(monkeypatch):
    """A PostgreSQL database for one test: a throwaway schema in TEST_DATABASE_URL's database,
    dropped afterwards. Tests are skipped when TEST_DATABASE_URL is unset. It is deliberately
    separate from DATABASE_URL so tests can never run against a real database."""
    if not TEST_URL:
        pytest.skip("TEST_DATABASE_URL is not set (needs a disposable PostgreSQL database)")
    schema = "t_" + uuid.uuid4().hex[:12]
    with psycopg.connect(TEST_URL, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")
    options = quote(f"-c search_path={schema}")
    sep = "&" if "?" in TEST_URL else "?"
    monkeypatch.setenv("DATABASE_URL", f"{TEST_URL}{sep}options={options}")
    db.close()
    yield schema
    db.close()
    with psycopg.connect(TEST_URL, autocommit=True) as admin:
        admin.execute(f"DROP SCHEMA {schema} CASCADE")
