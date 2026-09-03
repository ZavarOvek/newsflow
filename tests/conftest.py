"""Shared pytest fixtures.

db-touching tests run against a real local PostgreSQL (see .env.example /
.env.test) -- never SQLite or a mock. If DATABASE_URL isn't configured,
those tests skip with a message naming exactly what's missing.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from newsflow import db


def _load_test_env() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env.test"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ[key.strip()] = value.strip()


_load_test_env()


@pytest.fixture()
def conn():
    if "DATABASE_URL" not in os.environ:
        pytest.skip("DATABASE_URL not set — copy .env.example to .env.test and fill it in")
    connection = db.connect()
    db.init_schema(connection)
    yield connection
    with connection.cursor() as cur:
        cur.execute("TRUNCATE title_discrepancies, records, sources RESTART IDENTITY CASCADE")
    connection.commit()
    connection.close()
