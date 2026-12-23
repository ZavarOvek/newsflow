**English** | [Українська](README.uk.md)

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![CI](https://github.com/ZavarOvek/newsflow/actions/workflows/ci.yml/badge.svg)](https://github.com/ZavarOvek/newsflow/actions/workflows/ci.yml)

# newsflow

An ETL pipeline: RSS feeds of Ukrainian news outlets → PostgreSQL → a
data-quality report.

## Status: v0.1

What works now:

- Feed diagnostics that need no database (`check-feeds`)
- Ingest with `guid`-based deduplication, a title-change audit trail, and
  provenance on every record's body (`feed` / `fetched` / `none`)
- A follow-up fetch step that only makes a network request for records the
  feed didn't already supply a body for
- `robots.txt` enforcement and a configurable request ceiling / per-host
  delay on every outbound request
- A data-quality report: date coverage, duplicate URLs, empty bodies, title
  discrepancies
- Four configured sources, three reachable (`fakty.ua`'s feed is blocked by
  its own `robots.txt` — see [Design rationale](#design-rationale))

Next slices, deliberately out of scope for v0.1:

- Article body extraction with a versioned parser (right now `fetch` just
  strips markup and keeps the page's visible text — see rationale below)
- Cross-story deduplication (covers, reprints, near-duplicate articles)
- SQL analytics on which outlet published a story first

## Quick start

Requirements: Python 3.11+, a local or remote PostgreSQL 14+ (e.g. via
`docker run -e POSTGRES_PASSWORD=... -p 5432:5432 postgres:16`).

```bash
python -m venv .venv
./.venv/bin/pip install -r requirements-dev.txt   # .venv/Scripts/pip on Windows

cp .env.example .env   # set DATABASE_URL

python -m newsflow.cli check-feeds   # no DB needed
python -m newsflow.cli init-db
python -m newsflow.cli ingest
python -m newsflow.cli fetch
python -m newsflow.cli status
```

The install also puts a `newsflow` command on the PATH: `newsflow ingest` is
the same as `python -m newsflow.cli ingest`.

## Commands

| Command | What it does | Needs a DB |
|---|---|---|
| `check-feeds` | Diagnoses all four feeds: HTTP status, encoding, date tag, item count, whether `robots.txt` blocks it | No |
| `init-db` | Creates the schema. Idempotent — safe to run twice | Yes |
| `ingest` | Feeds → DB records (metadata, and body if the feed provides one) | Yes |
| `fetch` | Fills in bodies for records the feed didn't supply one for | Yes |
| `status` | Data-quality report | Yes |

## Schema

Three tables:

- **`sources`** — one row per feed: `name`, `feed_url`.
- **`records`** — one row per article: `source_id`, `guid`, `url`, `title`
  (never overwritten after first insert), `published_at`
  (`timestamptz`), `body`, `body_origin` (`feed` / `fetched` / `none`),
  `first_seen_at`, `fetch_attempts` (`fetch` takes the least-tried records
  first). Unique on `(source_id, guid)`.
- **`title_discrepancies`** — `record_id`, `new_title`, `noticed_at`: an
  audit log for headlines that changed after publication.

Full DDL: [`newsflow/db.py`](newsflow/db.py).

## Design rationale

**`robots.txt` is a disallow, not a warning.** One of the four configured
sources, `fakty.ua`, disallows its own feed path in `robots.txt`. That
source is simply excluded from the pipeline: respecting the disallow is
enforced unconditionally here, even at the cost of missing its data.

**The standard library isn't enough for this.** `urllib.robotparser`
doesn't support `*` wildcards in `Disallow`, so it read `fakty.ua`'s
`Disallow: /*feed` as not covering `/rss_feed/all` and silently allowed the
request — the opposite of the rule above. Caught by
[`test_disallow_wildcard_pattern_blocks_matching_path`](tests/test_fetch.py),
fixed by switching to [`protego`](https://github.com/scrapy/protego).

**`fetch` doesn't always make a request.** Some outlets ship the full
article body directly in the feed (`content:encoded`, or RBC's
non-standard `fulltext`). For records where that's the case, `fetch` makes
no network request at all — the body's origin is recorded as `feed` in
`body_origin`, verified by a test with no mock registered for that
article's URL at all: if `fetch` tried to request it, the test itself
would fail.

**Upsert never overwrites a title.** A headline edited after publication is
worth recording as its own fact. The original title stays; the new one is
logged in `title_discrepancies` with a timestamp, once per distinct variant:
later runs that see the same edited title add nothing.

**Article bodies never enter the repository.** That covers `data/` and
test fixtures alike — the text is copyrighted. Fixtures are short,
synthetic snippets written for the tests.

**A configurable request ceiling.** A maximum request count per run and a
minimum delay between requests to the same host, both adjustable via CLI
flags.

**`check-feeds` needs no database.** Whether the feeds are alive shouldn't
depend on any other infrastructure being up — it needs to run on a clean
machine.

**`published_at` is a `timestamptz`, parsed with its source offset.**
RFC 822 and ISO 8601 are handled separately, because different outlets put
different formats inside the same `pubDate` tag (RBC and Pravda use RFC
822; Ekonomichna Pravda uses ISO 8601).

## Tests

```bash
pytest -q
```

65 tests, 0 skipped, run against a real local PostgreSQL.

## License

MIT
