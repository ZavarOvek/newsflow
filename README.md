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
- Ingest with `guid`-based deduplication, a log of title changes, and a label
  showing where each article body came from (`feed` / `fetched` / `none`)
- A follow-up fetch step that only makes a network request for records the
  feed didn't already supply a body for
- `robots.txt` enforcement, a limit on the number of requests and a delay
  between requests to the same host
- A data-quality report: date coverage, duplicate URLs, empty bodies, title
  discrepancies
- Four configured sources, three reachable (`fakty.ua`'s feed is blocked by
  its own `robots.txt`, see [Design rationale](#design-rationale))

Not in v0.1, planned next:

- Article body extraction with a versioned parser (right now `fetch` just
  strips markup and keeps the page's visible text)
- Finding the same story in different outlets (reprints and rewrites)
- SQL analytics on which outlet published a story first

## Quick start

Requirements: Python 3.11+, a local or remote PostgreSQL 14+ (e.g. via
Docker, see the command below).

```bash
python -m venv .venv
source .venv/bin/activate   # .venv\Scripts\activate on Windows
pip install -r requirements-dev.txt

# if you have no PostgreSQL yet
docker run -d -e POSTGRES_USER=newsflow -e POSTGRES_PASSWORD=CHANGE_ME \
  -e POSTGRES_DB=newsflow -p 5432:5432 postgres:16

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

**robots.txt.** One of the four sources, `fakty.ua`, disallows its own feed
path in `robots.txt`, so it is excluded and its articles are missing from the
database. There is no option to override this. Every address, including
redirect targets, is checked against its host's `robots.txt` before the
request. If `robots.txt` itself is unavailable, requests are allowed.

The check uses [`protego`](https://github.com/scrapy/protego). The standard
`urllib.robotparser` has no support for `*` in `Disallow`, so it read
`Disallow: /*feed` as not covering `/rss_feed/all` and allowed the request.
The test
[`test_disallow_wildcard_pattern_blocks_matching_path`](tests/test_fetch.py)
caught this, and the library was replaced.

**Article bodies.** Some outlets put the full article in the feed
(`content:encoded`, or RBC-Ukraine's non-standard `fulltext`). Those bodies are
stored with `body_origin` set to `feed`, and `fetch` makes no request for them.
For other records `fetch` decodes the page with the charset from the
`Content-Type` header or the page's own `<meta>` tag, and falls back to UTF-8.

**Title changes.** The first title of an article is never overwritten. If the
outlet edits the headline later, the new version goes to `title_discrepancies`
with a timestamp, once per distinct variant.

**Copyright.** Article texts are copyrighted, so they are kept out of the
repository, including the test fixtures. Fixtures are short synthetic snippets
written for the tests.

**Request limits.** One run makes at most 50 requests (`--max-requests`) with a
2-second delay between requests to the same host (`--min-delay`). A redirect
counts as a request; loading `robots.txt`, once per host, does not. Whatever
`fetch` didn't get to is picked up by the next run.

**Dates.** `published_at` is a `timestamptz`. RFC 822 and ISO 8601 dates are
parsed separately, because outlets put both formats in the same `pubDate` tag
(RBC-Ukraine and Ukrainska Pravda use RFC 822, Ekonomichna Pravda uses ISO
8601).

## Tests

```bash
pytest -q
```

The database tests run against a real PostgreSQL. Put its address into
`.env.test` as `DATABASE_URL`, and use a separate database: its tables are
emptied after every test. Without `DATABASE_URL` these tests are skipped; with
it, all 78 pass.

## License

MIT
