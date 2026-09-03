"""Entry point: `python -m newsflow.cli <command>`. Five subcommands."""

from __future__ import annotations

import argparse
import sys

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


def _build_client(args: argparse.Namespace) -> fetch_mod.HttpClient:
    rate_limiter = fetch_mod.RateLimiter(
        max_requests=args.max_requests, min_delay=args.min_delay
    )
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
        "name", "status", "content-type", "parsed", "items",
        "date_tag", "date_example", "declared_enc", "actual_enc", "body", "error",
    ]
    rows = [
        [
            r.name, _cell(r.http_status), _cell(r.content_type), _cell(r.parsed_ok),
            _cell(r.item_count), r.date_tag, _cell(r.date_example),
            _cell(r.declared_encoding), _cell(r.actual_encoding), r.body_availability,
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="newsflow")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check-feeds", help="diagnose all four feeds, no DB required")
    _add_rate_limit_args(p)
    p.set_defaults(func=cmd_check_feeds)

    p = sub.add_parser("init-db", help="create the schema (idempotent)")
    p.set_defaults(func=cmd_init_db)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
