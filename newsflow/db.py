"""PostgreSQL access: connection, schema, upsert, and status queries.

All database I/O lives here. Callers pass already-parsed FeedItem values in;
this module never touches feedparser or the network.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import psycopg

from newsflow.feeds import FeedItem

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    feed_url TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
    id SERIAL PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    guid TEXT NOT NULL,
    url TEXT,
    title TEXT NOT NULL,
    published_at TIMESTAMPTZ,
    body TEXT,
    body_origin TEXT NOT NULL CHECK (body_origin IN ('feed', 'fetched', 'none')),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    fetch_attempts INTEGER NOT NULL DEFAULT 0,
    UNIQUE (source_id, guid)
);

-- For databases created before the column existed.
ALTER TABLE records ADD COLUMN IF NOT EXISTS fetch_attempts INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS title_discrepancies (
    id SERIAL PRIMARY KEY,
    record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    new_title TEXT NOT NULL,
    noticed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal KEY=VALUE .env loader (no python-dotenv dependency for this).

    Existing environment variables always win over the file, so a real
    deployment env is never shadowed by a stray local .env.
    """
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def connect() -> psycopg.Connection:
    load_dotenv()
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    return psycopg.connect(dsn)


def init_schema(conn: psycopg.Connection) -> None:
    """Create the schema if absent. Safe to call repeatedly: CREATE TABLE IF
    NOT EXISTS never drops or recreates an existing table."""
    with conn.cursor() as cur:
        cur.execute(SCHEMA)
    conn.commit()


def get_or_create_source(conn: psycopg.Connection, name: str, feed_url: str) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM sources WHERE name = %s", (name,))
        row = cur.fetchone()
        if row:
            return row[0]
        cur.execute(
            "INSERT INTO sources (name, feed_url) VALUES (%s, %s) RETURNING id",
            (name, feed_url),
        )
        source_id = cur.fetchone()[0]
    conn.commit()
    return source_id


@dataclass(frozen=True)
class UpsertOutcome:
    inserted: bool
    title_changed: bool


def upsert_record(conn: psycopg.Connection, source_id: int, item: FeedItem) -> UpsertOutcome:
    """Insert a record, or reconcile an existing one against a re-ingested item.

    Title is never overwritten: the first title seen is the record of what
    was published. A differing title on a re-ingest is recorded once in
    title_discrepancies; seeing the same edited title again on later runs
    adds nothing, so ``title_changed`` is True only when a new variant was
    recorded. Body is filled in only if the stored record does
    not have one yet, so a body obtained earlier via `fetch` is never
    clobbered by a later re-ingest that sees the same item without one.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, title, body FROM records WHERE source_id = %s AND guid = %s",
            (source_id, item.guid),
        )
        existing = cur.fetchone()

        if existing is None:
            cur.execute(
                """
                INSERT INTO records
                    (source_id, guid, url, title, published_at, body, body_origin)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    source_id,
                    item.guid,
                    item.url,
                    item.title,
                    item.published_at,
                    item.body,
                    "feed" if item.body else "none",
                ),
            )
            conn.commit()
            return UpsertOutcome(inserted=True, title_changed=False)

        record_id, existing_title, existing_body = existing
        title_changed = False
        if item.title != existing_title:
            cur.execute(
                "SELECT 1 FROM title_discrepancies WHERE record_id = %s AND new_title = %s",
                (record_id, item.title),
            )
            if cur.fetchone() is None:
                cur.execute(
                    "INSERT INTO title_discrepancies (record_id, new_title) VALUES (%s, %s)",
                    (record_id, item.title),
                )
                title_changed = True
        if existing_body is None and item.body:
            cur.execute(
                "UPDATE records SET body = %s, body_origin = 'feed' WHERE id = %s",
                (item.body, record_id),
            )
        conn.commit()
        return UpsertOutcome(inserted=False, title_changed=title_changed)


def records_missing_body(conn: psycopg.Connection) -> list[tuple[int, str]]:
    """(id, url) pairs with no body yet — what `fetch` needs to go get.

    Records whose body already arrived with the feed (e.g. every RBC item)
    never appear here, so `fetch` naturally makes no request for them.

    Least-tried records come first, so URLs that keep failing cannot use up
    the request budget before newer records get their turn. They are never
    given up on: a network outage would otherwise write off every record.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, url FROM records
            WHERE body IS NULL AND url IS NOT NULL
            ORDER BY fetch_attempts, id
            """
        )
        return cur.fetchall()


def record_fetch_attempt(conn: psycopg.Connection, record_id: int) -> None:
    """Count one attempt to fetch a body, whatever its outcome."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE records SET fetch_attempts = fetch_attempts + 1 WHERE id = %s", (record_id,)
        )
    conn.commit()


def set_fetched_body(conn: psycopg.Connection, record_id: int, body: str) -> None:
    """Store a body obtained by fetch.py's own network request."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE records SET body = %s, body_origin = 'fetched' WHERE id = %s",
            (body, record_id),
        )
    conn.commit()


def status_report(conn: psycopg.Connection) -> dict:
    """Data-quality snapshot: date coverage, empty bodies, duplicate URLs,
    and title discrepancies, per source."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.name,
                   count(*) AS total,
                   min(r.published_at) AS earliest,
                   max(r.published_at) AS latest,
                   count(*) FILTER (WHERE r.published_at IS NULL) AS missing_date,
                   count(*) FILTER (WHERE r.body IS NULL) AS empty_body
            FROM records r
            JOIN sources s ON s.id = r.source_id
            GROUP BY s.name
            ORDER BY s.name
            """
        )
        by_source = cur.fetchall()

        cur.execute(
            """
            SELECT s.name, r.url, count(*)
            FROM records r
            JOIN sources s ON s.id = r.source_id
            WHERE r.url IS NOT NULL
            GROUP BY s.name, r.url
            HAVING count(*) > 1
            ORDER BY count(*) DESC
            """
        )
        duplicate_urls = cur.fetchall()

        cur.execute(
            """
            SELECT r.id, s.name, r.title, td.new_title, td.noticed_at
            FROM title_discrepancies td
            JOIN records r ON r.id = td.record_id
            JOIN sources s ON s.id = r.source_id
            ORDER BY td.noticed_at DESC
            """
        )
        discrepancies = cur.fetchall()

    return {
        "by_source": by_source,
        "duplicate_urls": duplicate_urls,
        "title_discrepancies": discrepancies,
    }
