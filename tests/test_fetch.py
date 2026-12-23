"""Tests for newsflow.fetch: robots.txt enforcement and rate limiting.

All HTTP is mocked (requests_mock) -- no real network calls in this file.
"""

import pytest
import requests

from newsflow import fetch as fetch_mod


def _client(m, max_requests=50, min_delay=0.0, sleep=None, clock=None):
    session = requests.Session()
    rate_limiter = fetch_mod.RateLimiter(
        max_requests=max_requests,
        min_delay=min_delay,
        sleep=sleep or (lambda s: None),
        clock=clock or (lambda: 0.0),
    )
    return fetch_mod.HttpClient(rate_limiter=rate_limiter, session=session)


def test_get_returns_status_and_body(requests_mock):
    requests_mock.get("https://example.test/robots.txt", text="User-agent: *\nAllow: /\n")
    requests_mock.get(
        "https://example.test/feed.xml",
        text="<rss></rss>",
        headers={"Content-Type": "text/xml; charset=utf-8"},
    )
    client = _client(requests_mock)
    result = client.get("https://example.test/feed.xml")
    assert result.status_code == 200
    assert result.content_type == "text/xml; charset=utf-8"
    assert result.raw_bytes == b"<rss></rss>"


def test_disallowed_path_raises_and_makes_no_request(requests_mock):
    requests_mock.get(
        "https://example.test/robots.txt",
        text="User-agent: *\nDisallow: /private\n",
    )
    content_mock = requests_mock.get("https://example.test/private/page", text="secret")
    client = _client(requests_mock)
    with pytest.raises(fetch_mod.RobotsDisallowed):
        client.get("https://example.test/private/page")
    assert content_mock.call_count == 0


def test_allowed_path_is_fetched(requests_mock):
    requests_mock.get(
        "https://example.test/robots.txt",
        text="User-agent: *\nDisallow: /private\n",
    )
    requests_mock.get("https://example.test/public/page", text="ok")
    client = _client(requests_mock)
    result = client.get("https://example.test/public/page")
    assert result.raw_bytes == b"ok"


def test_missing_robots_txt_is_treated_as_allow_all(requests_mock):
    requests_mock.get("https://example.test/robots.txt", status_code=404)
    requests_mock.get("https://example.test/anything", text="fine")
    client = _client(requests_mock)
    result = client.get("https://example.test/anything")
    assert result.raw_bytes == b"fine"


def test_robots_txt_fetched_once_per_host(requests_mock):
    robots_mock = requests_mock.get(
        "https://example.test/robots.txt", text="User-agent: *\nAllow: /\n"
    )
    requests_mock.get("https://example.test/a", text="a")
    requests_mock.get("https://example.test/b", text="b")
    client = _client(requests_mock)
    client.get("https://example.test/a")
    client.get("https://example.test/b")
    assert robots_mock.call_count == 1


def test_rate_limiter_enforces_request_ceiling():
    limiter = fetch_mod.RateLimiter(
        max_requests=2, min_delay=0.0, sleep=lambda s: None, clock=lambda: 0.0
    )
    limiter.before_request("host-a")
    limiter.before_request("host-b")
    with pytest.raises(fetch_mod.RequestBudgetExceeded):
        limiter.before_request("host-c")


def test_rate_limiter_waits_between_requests_to_same_host():
    # clock() is called once by the first before_request (recording last-seen
    # time), then twice by the second (elapsed check, then recording again).
    clock_values = iter([0.0, 0.4, 0.4])
    slept = []
    limiter = fetch_mod.RateLimiter(
        max_requests=10,
        min_delay=2.0,
        sleep=lambda s: slept.append(s),
        clock=lambda: next(clock_values),
    )
    limiter.before_request("same-host")
    limiter.before_request("same-host")
    assert slept == [pytest.approx(1.6)]


def test_rate_limiter_no_wait_for_different_hosts():
    slept = []
    limiter = fetch_mod.RateLimiter(
        max_requests=10, min_delay=5.0, sleep=lambda s: slept.append(s), clock=lambda: 0.0
    )
    limiter.before_request("host-a")
    limiter.before_request("host-b")
    assert slept == []


def test_ceiling_is_checked_via_http_client(requests_mock):
    requests_mock.get("https://example.test/robots.txt", text="User-agent: *\nAllow: /\n")
    requests_mock.get("https://example.test/1", text="1")
    requests_mock.get("https://example.test/2", text="2")
    client = _client(requests_mock, max_requests=1)
    client.get("https://example.test/1")
    with pytest.raises(fetch_mod.RequestBudgetExceeded):
        client.get("https://example.test/2")


def test_disallow_wildcard_pattern_blocks_matching_path(requests_mock):
    # fakty.ua's real robots.txt uses `Disallow: /*feed`, which the stdlib
    # urllib.robotparser does not honor (it has no wildcard support) but a
    # spec-compliant parser must, since it's meant to catch exactly this
    # kind of feed URL.
    requests_mock.get(
        "https://example.test/robots.txt",
        text="User-agent: *\nDisallow: /*feed\n",
    )
    content_mock = requests_mock.get("https://example.test/rss_feed/all", text="secret")
    client = _client(requests_mock)
    with pytest.raises(fetch_mod.RobotsDisallowed):
        client.get("https://example.test/rss_feed/all")
    assert content_mock.call_count == 0


def test_disallow_wildcard_pattern_does_not_block_unrelated_path(requests_mock):
    requests_mock.get(
        "https://example.test/robots.txt",
        text="User-agent: *\nDisallow: /*feed\n",
    )
    requests_mock.get("https://example.test/rss", text="fine")
    client = _client(requests_mock)
    result = client.get("https://example.test/rss")
    assert result.raw_bytes == b"fine"


def test_robots_txt_network_error_fails_open(requests_mock):
    requests_mock.get("https://example.test/robots.txt", exc=requests.exceptions.ConnectTimeout)
    requests_mock.get("https://example.test/page", text="ok")
    client = _client(requests_mock)
    result = client.get("https://example.test/page")
    assert result.raw_bytes == b"ok"


def test_redirect_to_a_disallowed_path_is_not_followed(requests_mock):
    requests_mock.get(
        "https://example.test/robots.txt",
        text="User-agent: *\nDisallow: /private\n",
    )
    requests_mock.get(
        "https://example.test/public", status_code=302, headers={"Location": "/private/page"}
    )
    private_mock = requests_mock.get("https://example.test/private/page", text="secret")
    client = _client(requests_mock)
    with pytest.raises(fetch_mod.RobotsDisallowed, match="/private/page"):
        client.get("https://example.test/public")
    assert private_mock.call_count == 0


def test_redirect_to_another_host_checks_that_hosts_robots_txt(requests_mock):
    requests_mock.get("https://example.test/robots.txt", status_code=404)
    requests_mock.get("https://other.test/robots.txt", text="User-agent: *\nDisallow: /\n")
    requests_mock.get(
        "https://example.test/a", status_code=301, headers={"Location": "https://other.test/a"}
    )
    other_mock = requests_mock.get("https://other.test/a", text="secret")
    with pytest.raises(fetch_mod.RobotsDisallowed):
        _client(requests_mock).get("https://example.test/a")
    assert other_mock.call_count == 0


def test_allowed_redirect_is_followed_and_counts_as_a_request(requests_mock):
    requests_mock.get("https://example.test/robots.txt", status_code=404)
    requests_mock.get("https://example.test/old", status_code=301, headers={"Location": "/new"})
    requests_mock.get("https://example.test/new", text="ok")
    result = _client(requests_mock, max_requests=2).get("https://example.test/old")
    assert result.url == "https://example.test/old"
    assert result.final_url == "https://example.test/new"
    assert result.raw_bytes == b"ok"
    with pytest.raises(fetch_mod.RequestBudgetExceeded):
        _client(requests_mock, max_requests=1).get("https://example.test/old")


def test_redirect_loop_is_a_request_error(requests_mock):
    requests_mock.get("https://example.test/robots.txt", status_code=404)
    requests_mock.get("https://example.test/a", status_code=302, headers={"Location": "/a"})
    with pytest.raises(requests.TooManyRedirects):
        _client(requests_mock).get("https://example.test/a")
