# Changelog

All notable changes to this project are documented here.
Format loosely follows [Keep a Changelog](https://keepachangelog.com/).
Earlier history, before this file existed, is in `git log`.

## [Unreleased]

### Added
- Package metadata in `pyproject.toml` (`[project]`, version 0.1.0) and a
  `newsflow` console command; `requirements.txt` and `requirements-dev.txt`
  now install the package itself, so dependencies are declared in one place.
- CI runs the test suite on Python 3.11 and 3.12.

### Fixed
- `fetch` starts with the least-tried records (new `records.fetch_attempts`
  column), so URLs that keep failing no longer use up the request budget on
  every run. Run `newsflow init-db` once to add the column to an existing
  database.
- `fetch` reads the page charset from `<meta>` when the `Content-Type` header
  doesn't name one. Windows-1251 pages used to be stored as `�����`. An unknown
  charset name no longer stops the run.
- Redirects are followed hop by hop, and each address is checked against
  `robots.txt` first. A redirect could previously lead to a disallowed path.
  Every hop now counts towards `--max-requests`.
- A re-ingest that sees the same edited title no longer adds a row to
  `title_discrepancies` on every run; each variant is recorded once.
- `ingest` and `fetch` stop cleanly when the per-run request budget runs out,
  instead of exiting with a traceback.
- Non-2xx responses are skipped: an error page is no longer stored as an
  article body, and a feed answering with an error status is reported.
- Feed entries with neither a guid nor a link are skipped; a database error
  on one item is rolled back instead of aborting the rest of the ingest.

### Changed
- Code comments and test docstrings state their rules directly instead of
  pointing to a planning document that is not part of the repository.
