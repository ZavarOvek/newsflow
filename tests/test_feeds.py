"""Tests for newsflow.feeds — pure functions, synthetic fixtures only.

No real article text here: short, self-authored snippets that mimic the
structure of each publisher's feed (copyrighted article bodies never enter
fixtures).
"""

from datetime import UTC

import pytest

from newsflow import feeds

RBC_STYLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
  <title>Test Feed</title>
  <item>
    <title>Sample headline one</title>
    <link>https://example.test/news/one</link>
    <guid>https://example.test/news/one</guid>
    <pubDate>Thu, 03 Sep 2026 10:23:28 +0300</pubDate>
    <description>Teaser text.</description>
    <fulltext>Full article body goes here, own words.</fulltext>
    <content:encoded><![CDATA[<p>Full article body goes here, own words.</p>]]></content:encoded>
  </item>
</channel>
</rss>
"""

PRAVDA_STYLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
  <title>Test Feed</title>
  <item>
    <title>Empty body item</title>
    <link>https://example.test/news/empty</link>
    <guid>https://example.test/news/empty</guid>
    <pubDate>Thu, 03 Sep 2026 10:28:00 +0300</pubDate>
    <content:encoded><![CDATA[]]></content:encoded>
  </item>
  <item>
    <title>Filled body item</title>
    <link>https://example.test/news/filled</link>
    <guid>https://example.test/news/filled</guid>
    <pubDate>Thu, 03 Sep 2026 10:07:00 +0300</pubDate>
    <content:encoded><![CDATA[<p>Some placeholder body text.</p>]]></content:encoded>
  </item>
</channel>
</rss>
"""

EPRAVDA_STYLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
  <title>Test Feed</title>
  <item>
    <title>ISO date item</title>
    <link>https://example.test/news/iso</link>
    <guid>https://example.test/news/iso</guid>
    <pubDate>2026-09-03T10:25:00+03:00</pubDate>
    <content:encoded>Body text without CDATA wrapping.</content:encoded>
  </item>
</channel>
</rss>
"""

DESCRIPTION_ONLY_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Test Feed</title>
  <item>
    <title>Teaser only</title>
    <link>https://example.test/news/teaser</link>
    <guid>https://example.test/news/teaser</guid>
    <pubDate>Thu, 03 Sep 2026 09:00:00 +0300</pubDate>
    <description>Just a teaser, no body.</description>
  </item>
</channel>
</rss>
"""

NO_DATE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Test Feed</title>
  <item>
    <title>No date item</title>
    <link>https://example.test/news/nodate</link>
    <guid>https://example.test/news/nodate</guid>
    <description>No pubDate at all.</description>
  </item>
</channel>
</rss>
"""


def test_parse_item_datetime_rfc822_preserves_offset():
    dt = feeds.parse_item_datetime("Thu, 03 Sep 2026 10:23:28 +0300")
    assert dt is not None
    assert dt.utcoffset().total_seconds() == 3 * 3600
    assert dt.astimezone(UTC).hour == 7


def test_parse_item_datetime_iso8601_preserves_offset():
    dt = feeds.parse_item_datetime("2026-09-03T10:25:00+03:00")
    assert dt is not None
    assert dt.utcoffset().total_seconds() == 3 * 3600


def test_parse_item_datetime_invalid_returns_none():
    assert feeds.parse_item_datetime("not a date") is None


def test_parse_item_datetime_naive_string_returns_none():
    # No offset at all -- refuse to guess rather than assume UTC or local.
    assert feeds.parse_item_datetime("2026-09-03 10:25:00") is None


def test_detect_body_prefers_fulltext():
    parsed = feeds.parse_feed(RBC_STYLE_RSS)
    body, source = feeds.detect_body(parsed.entries[0])
    assert source == "fulltext"
    assert "Full article body" in body


def test_detect_body_empty_content_encoded_is_none():
    parsed = feeds.parse_feed(PRAVDA_STYLE_RSS)
    body, source = feeds.detect_body(parsed.entries[0])
    assert body is None
    assert source == "none"


def test_detect_body_nonempty_content_encoded():
    parsed = feeds.parse_feed(PRAVDA_STYLE_RSS)
    body, source = feeds.detect_body(parsed.entries[1])
    assert source == "content_encoded"
    assert "placeholder body" in body


def test_detect_body_description_only():
    parsed = feeds.parse_feed(DESCRIPTION_ONLY_RSS)
    body, source = feeds.detect_body(parsed.entries[0])
    assert body is None
    assert source == "description_only"


def test_detect_date_tag_rss_pubdate():
    parsed = feeds.parse_feed(RBC_STYLE_RSS)
    assert feeds.detect_date_tag(parsed.version, parsed.entries[0]) == "pubDate"


def test_detect_date_tag_missing():
    parsed = feeds.parse_feed(NO_DATE_RSS)
    assert feeds.detect_date_tag(parsed.version, parsed.entries[0]) == "немає"


def test_parse_feed_items_rbc_style():
    parsed = feeds.parse_feed(RBC_STYLE_RSS)
    items = feeds.parse_feed_items(parsed)
    assert len(items) == 1
    item = items[0]
    assert item.guid == "https://example.test/news/one"
    assert item.title == "Sample headline one"
    assert item.body_source == "fulltext"
    assert item.published_at.utcoffset().total_seconds() == 3 * 3600


def test_parse_feed_items_iso_date():
    parsed = feeds.parse_feed(EPRAVDA_STYLE_RSS)
    items = feeds.parse_feed_items(parsed)
    assert items[0].published_raw == "2026-09-03T10:25:00+03:00"
    assert items[0].published_at is not None
    assert items[0].body_source == "content_encoded"


def test_extract_declared_encoding_from_content_type():
    assert feeds.extract_declared_encoding("text/xml; charset=utf-8") == "utf-8"


def test_extract_declared_encoding_missing_charset():
    assert feeds.extract_declared_encoding("text/xml") is None


def test_extract_declared_encoding_none_content_type():
    assert feeds.extract_declared_encoding(None) is None


def test_diagnose_feed_reports_fulltext_and_pubdate():
    result = feeds.diagnose_feed(
        "test-source",
        "https://example.test/rss",
        "https://example.test/rss",
        200,
        "text/xml; charset=utf-8",
        RBC_STYLE_RSS,
    )
    assert result.parsed_ok is True
    assert result.item_count == 1
    assert result.date_tag == "pubDate"
    assert result.date_example == "Thu, 03 Sep 2026 10:23:28 +0300"
    assert result.body_availability == "fulltext"
    assert result.declared_encoding == "utf-8"
    assert result.actual_encoding == "utf-8"
    assert result.error is None


def test_diagnose_feed_empty_body_sample():
    result = feeds.diagnose_feed(
        "test-source",
        "https://example.test/rss",
        "https://example.test/rss",
        200,
        "text/xml; charset=utf-8",
        PRAVDA_STYLE_RSS,
    )
    # First entry in this fixture has an empty content:encoded.
    assert result.body_availability == "немає"


def test_diagnose_feed_no_items():
    empty_channel = (
        b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title></channel></rss>"""
    )
    result = feeds.diagnose_feed(
        "empty-source",
        "https://example.test/rss",
        "https://example.test/rss",
        200,
        "text/xml",
        empty_channel,
    )
    assert result.item_count == 0
    assert result.date_tag == "немає"
    assert result.body_availability == "немає"


def test_blocked_by_robots_has_no_request_facts():
    result = feeds.blocked_by_robots("fakty", "https://fakty.ua/rss_feed/all")
    assert result.http_status is None
    assert result.error is not None
    assert "robots" in result.error


def test_unreachable_carries_error_message():
    result = feeds.unreachable("dead-source", "https://dead.example/rss", "Connection refused")
    assert result.error == "Connection refused"
    assert result.item_count == 0


def test_extract_visible_text_strips_script_and_style():
    html = """
    <html><head><style>.x{color:red}</style></head>
    <body><script>alert(1)</script><p>Hello world.</p><p>Second paragraph.</p></body></html>
    """
    text = feeds.extract_visible_text(html)
    assert "Hello world." in text
    assert "Second paragraph." in text
    assert "alert" not in text
    assert "color:red" not in text


def test_extract_visible_text_empty_page():
    assert feeds.extract_visible_text("<html><body></body></html>") == ""


def test_entry_without_guid_or_link_is_skipped():
    xml = (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
        "<item><title>No identity</title><description>x</description></item>"
        "<item><title>Has link</title><link>https://example.test/a</link></item>"
        "</channel></rss>"
    )
    items = feeds.parse_feed_items(feeds.parse_feed(xml.encode()))
    assert [i.title for i in items] == ["Has link"]


PAGE = "<html><head>{meta}</head><body><p>Їжак і ґава</p></body></html>"


@pytest.mark.parametrize(
    ("meta", "encoding", "content_type"),
    [
        ("", "cp1251", "text/html; charset=windows-1251"),
        ('<meta charset="windows-1251">', "cp1251", "text/html"),
        (
            '<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">',
            "cp1251",
            None,
        ),
        ("", "utf-8", "text/html"),
        ("", "utf-8-sig", "text/html"),
        # An unknown charset name is skipped, not raised.
        ('<meta charset="windows-1251">', "cp1251", "text/html; charset=nonsense"),
        ("", "utf-8", "text/html; charset=nonsense"),
    ],
)
def test_decode_html_uses_the_declared_charset(meta, encoding, content_type):
    raw = PAGE.format(meta=meta).encode(encoding)
    assert feeds.extract_visible_text(feeds.decode_html(raw, content_type)) == "Їжак і ґава"
