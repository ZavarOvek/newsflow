"""HTTP client: the only place in this codebase that touches the network.

Every outbound request goes through HttpClient.get(), which enforces
robots.txt (a hard block, not a warning) and a configurable rate limit
before making the request.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import requests
from protego import Protego

USER_AGENT = "newsflow-bot/0.1 (portfolio ETL project; no aggressive crawling)"
DEFAULT_MAX_REQUESTS_PER_RUN = 50
DEFAULT_MIN_DELAY_SECONDS = 2.0
REQUEST_TIMEOUT_SECONDS = 15
MAX_REDIRECTS = 5


class RobotsDisallowed(Exception):
    """robots.txt forbids fetching this URL. No request was sent to it."""


class RequestBudgetExceeded(Exception):
    """The per-run request ceiling was reached."""


@dataclass(frozen=True)
class FetchResult:
    url: str
    final_url: str
    status_code: int
    content_type: str | None
    raw_bytes: bytes


def _host_root(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


class RateLimiter:
    """Caps requests per run and enforces a minimum pause per host.

    `sleep`/`clock` are injectable so tests can run without wall-clock waits.
    """

    def __init__(
        self,
        max_requests: int = DEFAULT_MAX_REQUESTS_PER_RUN,
        min_delay: float = DEFAULT_MIN_DELAY_SECONDS,
        sleep=time.sleep,
        clock=time.monotonic,
    ):
        self.max_requests = max_requests
        self.min_delay = min_delay
        self._sleep = sleep
        self._clock = clock
        self.request_count = 0
        self._last_request_at: dict[str, float] = {}

    def before_request(self, host: str) -> None:
        if self.request_count >= self.max_requests:
            raise RequestBudgetExceeded(
                f"reached the per-run ceiling of {self.max_requests} requests"
            )
        last = self._last_request_at.get(host)
        if last is not None:
            wait = self.min_delay - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self.request_count += 1
        self._last_request_at[host] = self._clock()


class RobotsCache:
    """Fetches and caches robots.txt per host for the life of a run.

    Uses protego rather than the stdlib urllib.robotparser: robotparser
    does not implement the `*`/`$` wildcard patterns some publishers rely
    on (e.g. fakty.ua's `Disallow: /*feed`, which is meant to block exactly
    the feed URLs this project needs) and would silently treat a disallowed
    URL as allowed — the opposite of what this client promises.

    A robots.txt that itself can't be fetched (network error, 5xx) is
    treated as allow-all — a missing robots.txt is not a disallow. A 4xx
    response is likewise treated as no robots.txt present, per the usual
    crawler convention.
    """

    def __init__(self, session: requests.Session, user_agent: str = USER_AGENT):
        self._session = session
        self._user_agent = user_agent
        self._parsers: dict[str, Protego] = {}

    def allowed(self, url: str) -> bool:
        host = _host_root(url)
        parser = self._parsers.get(host)
        if parser is None:
            try:
                resp = self._session.get(
                    f"{host}/robots.txt",
                    timeout=REQUEST_TIMEOUT_SECONDS,
                    headers={"User-Agent": self._user_agent},
                )
                text = "" if resp.status_code >= 400 else resp.text
            except requests.RequestException:
                text = ""
            parser = Protego.parse(text)
            self._parsers[host] = parser
        return parser.can_fetch(url, self._user_agent)


class HttpClient:
    """The imperative shell around requests: robots + rate limit + GET."""

    def __init__(
        self,
        rate_limiter: RateLimiter | None = None,
        robots: RobotsCache | None = None,
        session: requests.Session | None = None,
        user_agent: str = USER_AGENT,
    ):
        self._session = session or requests.Session()
        self._rate_limiter = rate_limiter or RateLimiter()
        self._robots = robots or RobotsCache(self._session, user_agent)
        self._user_agent = user_agent

    def get(self, url: str) -> FetchResult:
        """Fetch a URL, following redirects.

        Redirects are followed here and not inside requests, so that every
        hop is checked against robots.txt and counted by the rate limiter.
        """
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not self._robots.allowed(current):
                raise RobotsDisallowed(f"robots.txt disallows fetching {current}")
            self._rate_limiter.before_request(urlparse(current).netloc)
            resp = self._session.get(
                current,
                timeout=REQUEST_TIMEOUT_SECONDS,
                headers={"User-Agent": self._user_agent},
                allow_redirects=False,
            )
            target = self._session.get_redirect_target(resp)
            if target is None:
                return FetchResult(
                    url=url,
                    final_url=resp.url,
                    status_code=resp.status_code,
                    content_type=resp.headers.get("Content-Type"),
                    raw_bytes=resp.content,
                )
            current = urljoin(resp.url, target)
        raise requests.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects from {url}")
