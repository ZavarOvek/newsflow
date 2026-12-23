"""RSS/Atom feed parsing and diagnostics.

Pure functions only: everything here takes already-fetched bytes and returns
data. Network I/O (deciding *how* to fetch, robots.txt, retries) lives in
fetch.py; this module never opens a socket.
"""

from __future__ import annotations

import codecs
import email.utils
import re
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from typing import ClassVar

import feedparser


@dataclass(frozen=True)
class FeedSource:
    name: str
    feed_url: str


# The four publications this project covers. The list is fixed on purpose:
# a feed that turns out dead or blocked stays here and shows up as such in
# check-feeds, rather than being quietly swapped for a reachable one.
FEEDS: tuple[FeedSource, ...] = (
    FeedSource("rbc-ukraine", "https://www.rbc.ua/static/rss/all.ukr.rss.xml"),
    FeedSource("pravda", "https://www.pravda.com.ua/rss/"),
    FeedSource("epravda", "https://epravda.com.ua/rss/"),
    # The general feed for this publication is disallowed by its own
    # robots.txt (`Disallow: /*feed` matches `/rss_feed/all`). The URL below
    # is the correct one, found on https://fakty.ua/rss; it is deliberately
    # never requested by this codebase, because robots.txt is enforced as a
    # hard block (see fetch.RobotsCache). check-feeds reports the block
    # instead of a response.
    FeedSource("fakty", "https://fakty.ua/rss_feed/all"),
)

BODY_LABELS = {
    "content_encoded": "content:encoded",
    "fulltext": "fulltext",
    "description_only": "тільки description",
    "none": "немає",
}


@dataclass(frozen=True)
class FeedItem:
    guid: str
    url: str | None
    title: str
    published_raw: str | None
    published_at: datetime | None
    category: str | None
    author: str | None
    body: str | None
    body_source: str  # "content_encoded" | "fulltext" | "description_only" | "none"


@dataclass(frozen=True)
class FeedCheckResult:
    name: str
    feed_url: str
    final_url: str | None
    http_status: int | None
    content_type: str | None
    parsed_ok: bool
    item_count: int
    date_tag: str
    date_example: str | None
    declared_encoding: str | None
    actual_encoding: str | None
    body_availability: str
    error: str | None = None


def parse_item_datetime(raw: str) -> datetime | None:
    """Parse an RSS/Atom date string, preserving its original UTC offset.

    Handles RFC 822 (`Thu, 03 Sep 2026 10:23:28 +0300`, used by RBC and
    Pravda) and ISO 8601 (`2026-09-03T10:25:00+03:00`, used by Ekonomichna
    Pravda) without normalizing to UTC. Returns None for anything else
    rather than guessing.
    """
    raw = raw.strip()
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is not None:
            return dt
    except (TypeError, ValueError, IndexError):
        pass
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is not None:
            return dt
    except ValueError:
        pass
    return None


def detect_date_tag(feed_version: str, entry: dict) -> str:
    """Name the XML tag that supplied the date, for check-feeds diagnostics."""
    if "published" in entry:
        return "pubDate" if feed_version.startswith("rss") else "published"
    if "updated" in entry:
        return "updated"
    return "немає"


def detect_body(entry: dict) -> tuple[str | None, str]:
    """Pick the body text out of one feedparser entry, if any.

    Priority: a non-standard `<fulltext>` tag (RBC), then `content:encoded`
    (present-but-empty counts as absent), then a description-only entry,
    then nothing.
    """
    fulltext = entry.get("fulltext")
    if fulltext:
        return fulltext, "fulltext"
    content = entry.get("content")
    if content and content[0].get("value"):
        return content[0]["value"], "content_encoded"
    if entry.get("summary"):
        return None, "description_only"
    return None, "none"


def parse_feed_items(parsed) -> list[FeedItem]:
    """Turn a feedparser result into FeedItem records.

    Entries with neither a guid nor a link are skipped: without one of them
    there is no stable identity to deduplicate against, and the records
    table requires a guid.
    """
    items = []
    for entry in parsed.entries:
        if not (entry.get("id") or entry.get("link")):
            continue
        raw_date = entry.get("published")
        body, body_source = detect_body(entry)
        tags = entry.get("tags")
        items.append(
            FeedItem(
                guid=entry.get("id") or entry.get("link"),
                url=entry.get("link"),
                title=entry.get("title", ""),
                published_raw=raw_date,
                published_at=parse_item_datetime(raw_date) if raw_date else None,
                category=tags[0]["term"] if tags else None,
                author=entry.get("author"),
                body=body,
                body_source=body_source,
            )
        )
    return items


def extract_declared_encoding(content_type: str | None) -> str | None:
    """Pull the charset out of a Content-Type header, if present."""
    if not content_type:
        return None
    for part in content_type.split(";"):
        part = part.strip()
        if part.lower().startswith("charset="):
            return part.split("=", 1)[1].strip().strip('"').lower()
    return None


_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w:.-]+)", re.IGNORECASE)
# HTML requires the charset declaration within the first 1024 bytes; real pages
# overshoot that, so look a little further.
_META_SEARCH_BYTES = 4096


def decode_html(raw_bytes: bytes, content_type: str | None) -> str:
    """Decode a page with the charset it declares.

    Sources in order: byte order mark, Content-Type header, `<meta charset>`,
    then UTF-8. A charset name Python doesn't know is ignored.
    """
    if raw_bytes.startswith(codecs.BOM_UTF8):
        return raw_bytes.decode("utf-8-sig", errors="replace")
    meta = _META_CHARSET.search(raw_bytes[:_META_SEARCH_BYTES])
    declared = (extract_declared_encoding(content_type), meta and meta.group(1).decode("ascii"))
    for encoding in filter(None, declared):
        try:
            return raw_bytes.decode(encoding, errors="replace")
        except LookupError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def diagnose_feed(
    name: str,
    feed_url: str,
    final_url: str,
    http_status: int,
    content_type: str | None,
    raw_bytes: bytes,
) -> FeedCheckResult:
    """Diagnose an already-fetched feed response. No I/O — bytes in, facts out."""
    parsed = feedparser.parse(raw_bytes)
    version = parsed.get("version") or ""
    entries = parsed.entries

    date_tag = "немає"
    date_example = None
    body_availability = "немає"
    if entries:
        date_tag = detect_date_tag(version, entries[0])
        date_example = entries[0].get("published") or entries[0].get("updated")
        _, body_source = detect_body(entries[0])
        body_availability = BODY_LABELS[body_source]

    return FeedCheckResult(
        name=name,
        feed_url=feed_url,
        final_url=final_url,
        http_status=http_status,
        content_type=content_type,
        parsed_ok=not parsed.bozo,
        item_count=len(entries),
        date_tag=date_tag,
        date_example=date_example,
        declared_encoding=extract_declared_encoding(content_type),
        actual_encoding=parsed.get("encoding"),
        body_availability=body_availability,
    )


def parse_feed(raw_bytes: bytes):
    """Thin wrapper so callers outside this module don't need feedparser directly."""
    return feedparser.parse(raw_bytes)


class _VisibleTextExtractor(HTMLParser):
    _SKIP_TAGS: ClassVar[set[str]] = {"script", "style", "noscript", "head"}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self.chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._skip_depth == 0:
            text = data.strip()
            if text:
                self.chunks.append(text)


def extract_visible_text(html_text: str) -> str:
    """A minimal, unversioned HTML-to-text extractor for `fetch`'s article
    bodies: strips script/style/markup and joins what's left.

    Deliberately naive — whole-page visible text, not article-boundary
    detection. Full body parsing with parser versioning is out of scope for
    v0.1; this is only meant to fill records that have no
    body from the feed at all.
    """
    parser = _VisibleTextExtractor()
    parser.feed(html_text)
    return "\n".join(parser.chunks)


def blocked_by_robots(name: str, feed_url: str) -> FeedCheckResult:
    """A diagnostic row for a feed robots.txt forbids requesting at all."""
    return FeedCheckResult(
        name=name,
        feed_url=feed_url,
        final_url=None,
        http_status=None,
        content_type=None,
        parsed_ok=False,
        item_count=0,
        date_tag="немає",
        date_example=None,
        declared_encoding=None,
        actual_encoding=None,
        body_availability="немає",
        error="заблоковано robots.txt — запит не виконано",
    )


def unreachable(name: str, feed_url: str, error: str) -> FeedCheckResult:
    """A diagnostic row for a feed that could not be fetched or parsed at all."""
    return FeedCheckResult(
        name=name,
        feed_url=feed_url,
        final_url=None,
        http_status=None,
        content_type=None,
        parsed_ok=False,
        item_count=0,
        date_tag="немає",
        date_example=None,
        declared_encoding=None,
        actual_encoding=None,
        body_availability="немає",
        error=error,
    )
