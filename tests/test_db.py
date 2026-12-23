"""Tests for newsflow.db against a real local PostgreSQL (see conftest.conn)."""

from datetime import datetime, timedelta, timezone

from newsflow import db
from newsflow.feeds import FeedItem


def _item(
    guid="g1", url="https://example.test/1", title="Original title", body=None, body_source="none"
):
    return FeedItem(
        guid=guid,
        url=url,
        title=title,
        published_raw="Thu, 03 Sep 2026 10:00:00 +0300",
        published_at=datetime(2026, 9, 3, 10, 0, tzinfo=timezone(timedelta(hours=3))),
        category="News",
        author=None,
        body=body,
        body_source=body_source,
    )


def test_init_schema_is_idempotent(conn):
    db.init_schema(conn)
    db.init_schema(conn)  # must not raise, must not recreate anything


def test_get_or_create_source_is_stable(conn):
    first = db.get_or_create_source(conn, "test-source", "https://example.test/rss")
    second = db.get_or_create_source(conn, "test-source", "https://example.test/rss")
    assert first == second


def test_upsert_inserts_new_record(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    outcome = db.upsert_record(conn, source_id, _item())
    assert outcome.inserted is True
    assert outcome.title_changed is False


def test_reingest_same_item_does_not_duplicate(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item())
    outcome = db.upsert_record(conn, source_id, _item())
    assert outcome.inserted is False
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM records")
        assert cur.fetchone()[0] == 1


def test_title_is_never_overwritten_but_discrepancy_is_recorded(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(title="Original title"))
    outcome = db.upsert_record(conn, source_id, _item(title="Edited title"))
    assert outcome.inserted is False
    assert outcome.title_changed is True

    with conn.cursor() as cur:
        cur.execute("SELECT title FROM records WHERE guid = 'g1'")
        assert cur.fetchone()[0] == "Original title"
        cur.execute("SELECT new_title FROM title_discrepancies")
        assert cur.fetchone()[0] == "Edited title"


def test_reingest_identical_title_does_not_record_discrepancy(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(title="Same title"))
    db.upsert_record(conn, source_id, _item(title="Same title"))
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM title_discrepancies")
        assert cur.fetchone()[0] == 0


def test_body_is_filled_in_on_reingest_when_previously_absent(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(body=None))
    db.upsert_record(
        conn, source_id, _item(body="Now we have a body.", body_source="content_encoded")
    )
    with conn.cursor() as cur:
        cur.execute("SELECT body, body_origin FROM records WHERE guid = 'g1'")
        body, origin = cur.fetchone()
        assert body == "Now we have a body."
        assert origin == "feed"


def test_fetched_body_is_not_clobbered_by_a_bodyless_reingest(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(body=None))
    record_id = db.records_missing_body(conn)[0][0]
    db.set_fetched_body(conn, record_id, "Body obtained via network fetch.")

    db.upsert_record(conn, source_id, _item(body=None))  # feed still has no body this run

    with conn.cursor() as cur:
        cur.execute("SELECT body, body_origin FROM records WHERE guid = 'g1'")
        body, origin = cur.fetchone()
        assert body == "Body obtained via network fetch."
        assert origin == "fetched"


def test_records_missing_body_excludes_records_with_a_body(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(
        conn,
        source_id,
        _item(guid="has-body", url="https://example.test/a", body="text", body_source="fulltext"),
    )
    db.upsert_record(
        conn, source_id, _item(guid="no-body", url="https://example.test/b", body=None)
    )
    pending = db.records_missing_body(conn)
    assert [url for _id, url in pending] == ["https://example.test/b"]


def test_records_missing_body_puts_the_least_tried_first(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    for name in ("a", "b", "c"):
        db.upsert_record(
            conn, source_id, _item(guid=name, url=f"https://example.test/{name}", body=None)
        )
    ids = [record_id for record_id, _url in db.records_missing_body(conn)]
    db.record_fetch_attempt(conn, ids[0])
    db.record_fetch_attempt(conn, ids[0])
    db.record_fetch_attempt(conn, ids[1])
    assert [record_id for record_id, _url in db.records_missing_body(conn)] == [
        ids[2],
        ids[1],
        ids[0],
    ]


def test_init_schema_adds_fetch_attempts_to_an_older_database(conn):
    with conn.cursor() as cur:
        cur.execute("ALTER TABLE records DROP COLUMN fetch_attempts")
    conn.commit()
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(guid="old", url="https://example.test/old", body=None))

    db.init_schema(conn)

    assert [url for _id, url in db.records_missing_body(conn)] == ["https://example.test/old"]


def test_status_report_counts_by_source(conn):
    source_id = db.get_or_create_source(conn, "rbc-ukraine", "https://example.test/rss")
    db.upsert_record(
        conn,
        source_id,
        _item(guid="a", url="https://example.test/a", body="x", body_source="fulltext"),
    )
    db.upsert_record(conn, source_id, _item(guid="b", url="https://example.test/b", body=None))

    report = db.status_report(conn)
    row = next(r for r in report["by_source"] if r[0] == "rbc-ukraine")
    _name, total, _earliest, _latest, missing_date, empty_body = row
    assert total == 2
    assert missing_date == 0
    assert empty_body == 1


def test_status_report_flags_duplicate_urls(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(guid="a", url="https://example.test/same"))
    db.upsert_record(conn, source_id, _item(guid="b", url="https://example.test/same"))
    report = db.status_report(conn)
    assert any(
        url == "https://example.test/same" and count == 2
        for _s, url, count in report["duplicate_urls"]
    )


def test_same_edited_title_is_recorded_once_across_reingests(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(title="Original title"))
    outcomes = [db.upsert_record(conn, source_id, _item(title="Edited title")) for _ in range(3)]
    assert [o.title_changed for o in outcomes] == [True, False, False]
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM title_discrepancies")
        assert cur.fetchone()[0] == 1


def test_a_second_distinct_edit_is_recorded_too(conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    db.upsert_record(conn, source_id, _item(title="Original title"))
    db.upsert_record(conn, source_id, _item(title="Edit one"))
    outcome = db.upsert_record(conn, source_id, _item(title="Edit two"))
    assert outcome.title_changed is True
    with conn.cursor() as cur:
        cur.execute("SELECT new_title FROM title_discrepancies ORDER BY id")
        assert [row[0] for row in cur.fetchall()] == ["Edit one", "Edit two"]
