"""Tests for newsflow.cli -- one per subcommand, per the brief's acceptance criteria."""

from newsflow import cli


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
    requests_mock.get(
        "https://fakty.ua/robots.txt", text="User-agent: *\nDisallow: /*feed\n"
    )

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
