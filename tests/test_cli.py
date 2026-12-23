"""Tests for newsflow.cli -- at least one per subcommand."""

import pytest
import requests

from newsflow import cli, db


def test_check_feeds_reports_all_sources_no_db_needed(requests_mock, capsys):
    for source in ("rbc.ua", "pravda.com.ua", "epravda.com.ua", "fakty.ua"):
        requests_mock.get(f"https://{source}/robots.txt", status_code=404)
        requests_mock.get(f"https://www.{source}/robots.txt", status_code=404)

    requests_mock.get(
        "https://www.rbc.ua/static/rss/all.ukr.rss.xml",
        text=(
            '<?xml version="1.0"?><rss version="2.0" '
            'xmlns:content="http://purl.org/rss/1.0/modules/content/">'
            "<channel><title>T</title><item><title>Item</title>"
            "<link>https://www.rbc.ua/x</link><guid>g1</guid>"
            "<pubDate>Thu, 03 Sep 2026 10:23:28 +0300</pubDate>"
            "<fulltext>Body</fulltext></item></channel></rss>"
        ),
        headers={"Content-Type": "text/xml; charset=utf-8"},
    )
    requests_mock.get("https://www.pravda.com.ua/rss/", status_code=500)
    requests_mock.get("https://epravda.com.ua/rss/", status_code=500)
    requests_mock.get("https://fakty.ua/robots.txt", text="User-agent: *\nDisallow: /*feed\n")

    exit_code = cli.main(["check-feeds"])
    assert exit_code == 0

    out = capsys.readouterr().out
    assert "rbc-ukraine" in out
    assert "pravda" in out
    assert "epravda" in out
    assert "fakty" in out
    assert "robots" in out  # fakty's blocked-by-robots row


def test_init_db_twice_is_a_noop_the_second_time(conn):
    assert cli.main(["init-db"]) == 0
    assert cli.main(["init-db"]) == 0
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('records')")
        assert cur.fetchone()[0] == "records"


RBC_ITEM_XML = (
    '<?xml version="1.0"?><rss version="2.0" '
    'xmlns:content="http://purl.org/rss/1.0/modules/content/">'
    "<channel><title>T</title><item><title>Headline</title>"
    "<link>https://www.rbc.ua/news/1</link><guid>rbc-1</guid>"
    "<pubDate>Thu, 03 Sep 2026 10:23:28 +0300</pubDate>"
    "<fulltext>Full body from feed.</fulltext></item></channel></rss>"
)

NO_BODY_ITEM_XML = (
    '<?xml version="1.0"?><rss version="2.0">'
    "<channel><title>T</title><item><title>Headline 2</title>"
    "<link>https://www.pravda.com.ua/news/2</link><guid>pravda-1</guid>"
    "<pubDate>Thu, 03 Sep 2026 10:28:00 +0300</pubDate>"
    "<description>Teaser only.</description></item></channel></rss>"
)


def _mock_all_robots_allow(requests_mock):
    for host in (
        "https://www.rbc.ua",
        "https://www.pravda.com.ua",
        "https://epravda.com.ua",
        "https://fakty.ua",
    ):
        requests_mock.get(f"{host}/robots.txt", status_code=404)


def _mock_feeds(requests_mock):
    requests_mock.get(
        "https://www.rbc.ua/static/rss/all.ukr.rss.xml",
        text=RBC_ITEM_XML,
        headers={"Content-Type": "text/xml"},
    )
    requests_mock.get(
        "https://www.pravda.com.ua/rss/",
        text=NO_BODY_ITEM_XML,
        headers={"Content-Type": "text/xml"},
    )
    requests_mock.get("https://epravda.com.ua/rss/", status_code=500)
    # fakty's real robots.txt blocks its feed with a wildcard Disallow;
    # this overrides the blanket allow registered above for that one host.
    requests_mock.get("https://fakty.ua/robots.txt", text="User-agent: *\nDisallow: /*feed\n")


def test_ingest_inserts_reachable_items_and_skips_the_rest(requests_mock, conn):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)

    assert cli.main(["ingest"]) == 0

    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM records")
        assert cur.fetchone()[0] == 2  # rbc + pravda; epravda 500s, fakty robots-blocked


def test_reingest_does_not_duplicate_rows(requests_mock, conn):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)

    cli.main(["ingest"])
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM records")
        first_count = cur.fetchone()[0]

    cli.main(["ingest"])
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM records")
        second_count = cur.fetchone()[0]

    assert second_count == first_count


def test_fetch_makes_no_request_for_records_with_a_feed_body(requests_mock, conn):
    # Isolate the RBC case (its feed carries full bodies): every other feed comes
    # back empty, so the only record in the DB is one with a body already
    # supplied by the feed. No mock is registered for the RBC article URL
    # itself -- if `fetch` tried to request it anyway, requests_mock would
    # raise NoMockAddress and this test would fail. That absence is the point.
    _mock_all_robots_allow(requests_mock)
    requests_mock.get(
        "https://www.rbc.ua/static/rss/all.ukr.rss.xml",
        text=RBC_ITEM_XML,
        headers={"Content-Type": "text/xml"},
    )
    empty_rss = '<?xml version="1.0"?><rss version="2.0"><channel><title>T</title></channel></rss>'
    requests_mock.get("https://www.pravda.com.ua/rss/", text=empty_rss)
    requests_mock.get("https://epravda.com.ua/rss/", text=empty_rss)
    requests_mock.get("https://fakty.ua/robots.txt", text="User-agent: *\nDisallow: /*feed\n")

    cli.main(["ingest"])
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM records")
        assert cur.fetchone()[0] == 1

    assert cli.main(["fetch"]) == 0
    with conn.cursor() as cur:
        cur.execute("SELECT body_origin FROM records WHERE guid = 'rbc-1'")
        assert cur.fetchone()[0] == "feed"


def test_fetch_fills_missing_body_via_network(requests_mock, conn):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    cli.main(["ingest"])

    requests_mock.get(
        "https://www.pravda.com.ua/news/2",
        text="<html><body><p>Fetched article text.</p></body></html>",
        headers={"Content-Type": "text/html; charset=utf-8"},
    )
    assert cli.main(["fetch"]) == 0

    with conn.cursor() as cur:
        cur.execute("SELECT body, body_origin FROM records WHERE guid = 'pravda-1'")
        body, origin = cur.fetchone()
    assert "Fetched article text." in body
    assert origin == "fetched"


def test_status_reports_source_totals_and_discrepancies(requests_mock, conn, capsys):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    cli.main(["ingest"])
    capsys.readouterr()  # discard ingest's own stdout

    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "by source" in out
    assert "rbc-ukraine" in out
    assert "duplicate URLs (0)" in out
    assert "title discrepancies (0)" in out


def test_status_reflects_a_title_discrepancy(requests_mock, conn, capsys):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    cli.main(["ingest"])

    edited_rbc_xml = RBC_ITEM_XML.replace("Headline", "Edited headline")
    requests_mock.get(
        "https://www.rbc.ua/static/rss/all.ukr.rss.xml",
        text=edited_rbc_xml,
        headers={"Content-Type": "text/xml"},
    )
    cli.main(["ingest"])
    capsys.readouterr()

    cli.main(["status"])
    out = capsys.readouterr().out
    assert "title discrepancies (1)" in out
    assert "Edited headline" in out


def test_fetch_respects_robots_disallow_for_article_url(requests_mock, conn):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    cli.main(["ingest"])

    # Override the blanket allow: this publisher now disallows /news/.
    requests_mock.get(
        "https://www.pravda.com.ua/robots.txt",
        text="User-agent: *\nDisallow: /news/\n",
    )
    assert cli.main(["fetch"]) == 0
    with conn.cursor() as cur:
        cur.execute("SELECT body FROM records WHERE guid = 'pravda-1'")
        assert cur.fetchone()[0] is None


def test_fetch_stops_cleanly_when_the_request_budget_runs_out(requests_mock, conn, capsys):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    cli.main(["ingest"])
    capsys.readouterr()

    # ingest leaves one record without a body (pravda-1); a budget of zero
    # requests means fetch cannot make even that one.
    assert cli.main(["fetch", "--max-requests", "0", "--min-delay", "0"]) == 0
    out = capsys.readouterr().out
    assert "stopping:" in out
    assert "fetch: filled 0 of 1 pending bodies" in out


def test_dead_urls_do_not_starve_newer_records(requests_mock, conn):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    with conn.cursor() as cur:
        for name in ("dead-1", "dead-2", "alive"):
            cur.execute(
                "INSERT INTO records (source_id, guid, url, title, body_origin)"
                " VALUES (%s, %s, %s, %s, 'none')",
                (source_id, name, f"https://example.test/{name}", name),
            )
    conn.commit()
    requests_mock.get("https://example.test/robots.txt", status_code=404)
    requests_mock.get("https://example.test/dead-1", status_code=404)
    requests_mock.get("https://example.test/dead-2", status_code=404)
    requests_mock.get(
        "https://example.test/alive",
        text="<html><body><p>Alive.</p></body></html>",
        headers={"Content-Type": "text/html; charset=utf-8"},
    )

    # The budget covers the two dead URLs only; the second run must move on.
    cli.main(["fetch", "--max-requests", "2", "--min-delay", "0"])
    cli.main(["fetch", "--max-requests", "2", "--min-delay", "0"])

    with conn.cursor() as cur:
        cur.execute("SELECT body FROM records WHERE guid = 'alive'")
        assert "Alive." in cur.fetchone()[0]


@pytest.mark.parametrize("failure", ["network", "robots"])
def test_fetch_counts_attempts_that_got_no_response(requests_mock, conn, failure):
    source_id = db.get_or_create_source(conn, "s", "https://example.test/rss")
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO records (source_id, guid, url, title, body_origin)"
            " VALUES (%s, 'g', 'https://example.test/a', 'T', 'none')",
            (source_id,),
        )
    conn.commit()
    if failure == "network":
        requests_mock.get("https://example.test/robots.txt", status_code=404)
        requests_mock.get("https://example.test/a", exc=requests.ConnectTimeout)
    else:
        requests_mock.get("https://example.test/robots.txt", text="User-agent: *\nDisallow: /\n")

    assert cli.main(["fetch", "--min-delay", "0"]) == 0

    with conn.cursor() as cur:
        cur.execute("SELECT fetch_attempts, body FROM records")
        assert cur.fetchone() == (1, None)


def test_ingest_stops_cleanly_when_the_request_budget_runs_out(requests_mock, conn, capsys):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    assert cli.main(["ingest", "--max-requests", "1", "--min-delay", "0"]) == 0
    out = capsys.readouterr().out
    assert "stopping:" in out
    assert "ingest: saw 1 items, inserted 1 new records" in out


def test_fetch_does_not_store_an_error_page_as_body(requests_mock, conn):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    cli.main(["ingest"])

    requests_mock.get(
        "https://www.pravda.com.ua/news/2",
        status_code=404,
        text="<html><body><h1>Сторінку не знайдено</h1></body></html>",
        headers={"Content-Type": "text/html; charset=utf-8"},
    )
    assert cli.main(["fetch"]) == 0
    with conn.cursor() as cur:
        cur.execute("SELECT body, body_origin FROM records WHERE guid = 'pravda-1'")
        assert cur.fetchone() == (None, "none")


def test_ingest_skips_a_feed_that_answers_with_an_error_status(requests_mock, conn, capsys):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)
    cli.main(["ingest"])
    out = capsys.readouterr().out
    assert "epravda: skipped — HTTP 500" in out


def test_ingest_survives_an_item_the_database_rejects(requests_mock, conn, monkeypatch):
    _mock_all_robots_allow(requests_mock)
    _mock_feeds(requests_mock)

    real_upsert = cli.db.upsert_record

    def upsert_failing_for_rbc(conn_, source_id, item):
        if item.guid == "rbc-1":
            with conn_.cursor() as cur:
                cur.execute("SELECT 1/0")  # a real server-side error
        return real_upsert(conn_, source_id, item)

    monkeypatch.setattr(cli.db, "upsert_record", upsert_failing_for_rbc)
    assert cli.main(["ingest"]) == 0
    with conn.cursor() as cur:
        cur.execute("SELECT guid FROM records")
        assert [row[0] for row in cur.fetchall()] == ["pravda-1"]
