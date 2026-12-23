"""Entry point: `python -m newsflow.cli <command>`. Five subcommands."""

from __future__ import annotations

import argparse
import sys

import psycopg
import requests

from newsflow import db, feeds
from newsflow import fetch as fetch_mod


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells))

    print(fmt(headers))
    print(fmt(["-" * w for w in widths]))
    for row in rows:
        print(fmt(row))


def _cell(value) -> str:
    return "" if value is None else str(value)


def _is_success(status_code: int) -> bool:
    return 200 <= status_code < 300


def _build_client(args: argparse.Namespace) -> fetch_mod.HttpClient:
    rate_limiter = fetch_mod.RateLimiter(max_requests=args.max_requests, min_delay=args.min_delay)
    return fetch_mod.HttpClient(rate_limiter=rate_limiter)


def _add_rate_limit_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-requests",
        type=int,
        default=fetch_mod.DEFAULT_MAX_REQUESTS_PER_RUN,
        help="ceiling on HTTP requests made during this run",
    )
    parser.add_argument(
        "--min-delay",
        type=float,
        default=fetch_mod.DEFAULT_MIN_DELAY_SECONDS,
        help="minimum seconds between requests to the same host",
    )


def cmd_check_feeds(args: argparse.Namespace) -> int:
    client = _build_client(args)
    results: list[feeds.FeedCheckResult] = []
    for source in feeds.FEEDS:
        try:
            result = client.get(source.feed_url)
        except fetch_mod.RequestBudgetExceeded as exc:
            results.append(feeds.unreachable(source.name, source.feed_url, str(exc)))
            continue
        except fetch_mod.RobotsDisallowed:
            results.append(feeds.blocked_by_robots(source.name, source.feed_url))
            continue
        except requests.RequestException as exc:
            results.append(feeds.unreachable(source.name, source.feed_url, str(exc)))
            continue
        results.append(
            feeds.diagnose_feed(
                source.name,
                source.feed_url,
                result.final_url,
                result.status_code,
                result.content_type,
                result.raw_bytes,
            )
        )

    headers = [
        "name",
        "status",
        "content-type",
        "parsed",
        "items",
        "date_tag",
        "date_example",
        "declared_enc",
        "actual_enc",
        "body",
        "error",
    ]
    rows = [
        [
            r.name,
            _cell(r.http_status),
            _cell(r.content_type),
            _cell(r.parsed_ok),
            _cell(r.item_count),
            r.date_tag,
            _cell(r.date_example),
            _cell(r.declared_encoding),
            _cell(r.actual_encoding),
            r.body_availability,
            _cell(r.error),
        ]
        for r in results
    ]
    _print_table(headers, rows)
    return 0


def cmd_init_db(args: argparse.Namespace) -> int:
    conn = db.connect()
    try:
        db.init_schema(conn)
    finally:
        conn.close()
    print("schema is up to date")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    client = _build_client(args)
    conn = db.connect()
    try:
        seen = 0
        inserted = 0
        for source in feeds.FEEDS:
            try:
                result = client.get(source.feed_url)
            except fetch_mod.RequestBudgetExceeded as exc:
                print(f"stopping: {exc}")
                break
            except fetch_mod.RobotsDisallowed as exc:
                print(f"{source.name}: skipped — {exc}")
                continue
            except requests.RequestException as exc:
                print(f"{source.name}: fetch failed — {exc}")
                continue
            if not _is_success(result.status_code):
                print(f"{source.name}: skipped — HTTP {result.status_code}")
                continue
            parsed = feeds.parse_feed(result.raw_bytes)
            items = feeds.parse_feed_items(parsed)
            source_id = db.get_or_create_source(conn, source.name, source.feed_url)
            for item in items:
                seen += 1
                try:
                    outcome = db.upsert_record(conn, source_id, item)
                except psycopg.Error as exc:
                    # One bad item must not poison the connection for the rest.
                    conn.rollback()
                    print(f"{source.name}: item guid={item.guid} not stored — {exc}")
                    continue
                if outcome.inserted:
                    inserted += 1
                if outcome.title_changed:
                    print(f"{source.name}: title changed for guid={item.guid}")
        print(f"ingest: saw {seen} items, inserted {inserted} new records")
        return 0
    finally:
        conn.close()


def cmd_fetch(args: argparse.Namespace) -> int:
    client = _build_client(args)
    conn = db.connect()
    try:
        pending = db.records_missing_body(conn)
        filled = 0
        for record_id, url in pending:
            try:
                result = client.get(url)
            except fetch_mod.RequestBudgetExceeded as exc:
                print(f"stopping: {exc}")
                break
            except fetch_mod.RobotsDisallowed:
                db.record_fetch_attempt(conn, record_id)
                print(f"record {record_id}: robots.txt disallows {url} — skipped")
                continue
            except requests.RequestException as exc:
                db.record_fetch_attempt(conn, record_id)
                print(f"record {record_id}: fetch failed for {url} — {exc}")
                continue
            db.record_fetch_attempt(conn, record_id)
            if not _is_success(result.status_code):
                # An error page's visible text is not the article body.
                print(f"record {record_id}: HTTP {result.status_code} for {url} — skipped")
                continue
            encoding = feeds.extract_declared_encoding(result.content_type) or "utf-8"
            html_text = result.raw_bytes.decode(encoding, errors="replace")
            body = feeds.extract_visible_text(html_text)
            if body:
                db.set_fetched_body(conn, record_id, body)
                filled += 1
        print(f"fetch: filled {filled} of {len(pending)} pending bodies")
        return 0
    finally:
        conn.close()


def cmd_status(args: argparse.Namespace) -> int:
    conn = db.connect()
    try:
        report = db.status_report(conn)
    finally:
        conn.close()

    print("=== by source ===")
    _print_table(
        ["source", "total", "earliest", "latest", "missing_date", "empty_body"],
        [[_cell(c) for c in row] for row in report["by_source"]],
    )

    print(f"\n=== duplicate URLs ({len(report['duplicate_urls'])}) ===")
    if report["duplicate_urls"]:
        _print_table(
            ["source", "url", "count"],
            [[_cell(c) for c in row] for row in report["duplicate_urls"]],
        )

    print(f"\n=== title discrepancies ({len(report['title_discrepancies'])}) ===")
    if report["title_discrepancies"]:
        _print_table(
            ["record_id", "source", "original_title", "new_title", "noticed_at"],
            [[_cell(c) for c in row] for row in report["title_discrepancies"]],
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="newsflow")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check-feeds", help="diagnose all four feeds, no DB required")
    _add_rate_limit_args(p)
    p.set_defaults(func=cmd_check_feeds)

    p = sub.add_parser("init-db", help="create the schema (idempotent)")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("ingest", help="feeds -> DB records")
    _add_rate_limit_args(p)
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("fetch", help="fill in bodies missing after ingest")
    _add_rate_limit_args(p)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("status", help="data-quality report")
    p.set_defaults(func=cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
