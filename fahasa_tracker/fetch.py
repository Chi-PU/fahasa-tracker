"""Polite HTTP fetching with robots.txt checks, rate limiting, retries and a raw page archive.

Every page fetched is saved gzip-compressed under data/raw/<date>/. If the file is already
there, it is read from disk instead of being fetched again, so re-running a day costs
Fahasa nothing and a parser fix can be re-applied to old pages (see `reparse`).
"""
from __future__ import annotations

import gzip
import logging
import random
import time
from dataclasses import dataclass
from pathlib import Path
from urllib import robotparser
from urllib.parse import urlsplit

import requests

from .config import Config

log = logging.getLogger(__name__)


class FetchError(Exception):
    def __init__(self, url: str, reason: str):
        super().__init__(f"{reason}: {url}")
        self.url = url
        self.reason = reason


class RobotsDisallowed(FetchError):
    def __init__(self, url: str):
        super().__init__(url, "blocked by robots.txt")


class BudgetExhausted(Exception):
    """The per-run request cap was reached."""


class TooManyErrors(Exception):
    """Too many pages failed in a row; the site may be down or blocking us."""


@dataclass
class Page:
    url: str
    html: str
    from_cache: bool
    raw_path: Path


class PoliteFetcher:
    def __init__(
        self,
        cfg: Config,
        *,
        session: requests.Session | None = None,
        sleep=time.sleep,
        clock=time.monotonic,
        robots_txt: str | None = None,
    ):
        self.cfg = cfg
        self.session = session or requests.Session()
        self.session.headers.update(
            {"User-Agent": cfg.user_agent, "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.5"}
        )
        self._sleep = sleep
        self._clock = clock
        self._last_request_at: float | None = None
        self.requests_made = 0
        self.pages_from_cache = 0
        self._consecutive_errors = 0
        self._host = urlsplit(cfg.base_url).netloc
        self.robots = robotparser.RobotFileParser()
        self.crawl_delay = 0.0
        if robots_txt is not None:
            self.robots.parse(robots_txt.splitlines())
        else:
            self._load_robots()

    # ---- robots.txt -------------------------------------------------------------------
    def _load_robots(self) -> None:
        url = f"{self.cfg.base_url}/robots.txt"
        try:
            resp = self._request(url)
        except FetchError as e:
            raise FetchError(url, f"robots.txt unreachable ({e.reason}); not crawling") from e
        if resp.status_code == 200:
            self.robots.parse(resp.text.splitlines())
        elif 400 <= resp.status_code < 500:
            # RFC 9309: a missing robots.txt means no restrictions.
            self.robots.parse([])
        else:
            raise FetchError(url, f"robots.txt returned HTTP {resp.status_code}; not crawling")
        delay = self.robots.crawl_delay(self.cfg.user_agent)
        self.crawl_delay = float(delay) if delay else 0.0
        log.info("robots.txt loaded (crawl-delay: %s)", delay or "none")

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.netloc != self._host or parts.scheme != "https":
            return False
        return self.robots.can_fetch(self.cfg.user_agent, url)

    # ---- fetching -----------------------------------------------------------------------
    def get(self, url: str, raw_path: Path) -> Page:
        """Return the page from the archive if present, otherwise fetch and archive it."""
        if raw_path.exists():
            self.pages_from_cache += 1
            return Page(url, gzip.decompress(raw_path.read_bytes()).decode("utf-8"), True, raw_path)
        if not self.allowed(url):
            raise RobotsDisallowed(url)
        try:
            resp = self._request(url)
            if resp.status_code != 200:
                raise FetchError(url, f"HTTP {resp.status_code}")
            if not self.allowed(resp.url):
                raise FetchError(url, f"redirected to a page we may not fetch ({resp.url})")
        except FetchError:
            self._consecutive_errors += 1
            if self._consecutive_errors >= self.cfg.stop_after_errors:
                raise TooManyErrors(
                    f"{self._consecutive_errors} pages failed in a row; stopping this run"
                )
            raise
        self._consecutive_errors = 0
        html = resp.content.decode("utf-8", errors="replace")
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = raw_path.with_suffix(raw_path.suffix + ".part")
        tmp.write_bytes(gzip.compress(html.encode("utf-8"), compresslevel=9))
        tmp.replace(raw_path)
        return Page(url, html, False, raw_path)

    def _request(self, url: str) -> requests.Response:
        last_reason = "no attempt made"
        for attempt in range(self.cfg.max_retries + 1):
            if self.requests_made >= self.cfg.max_requests:
                raise BudgetExhausted(f"request cap of {self.cfg.max_requests} reached")
            self._throttle()
            self.requests_made += 1
            try:
                resp = self.session.get(url, timeout=self.cfg.timeout)
            except requests.RequestException as e:
                last_reason = type(e).__name__
                retry_after = None
            else:
                if resp.status_code != 429 and resp.status_code < 500:
                    return resp
                last_reason = f"HTTP {resp.status_code}"
                retry_after = resp.headers.get("Retry-After")
            if attempt < self.cfg.max_retries:
                wait = min(120.0, 10.0 * 2**attempt)
                if retry_after and retry_after.isdigit():
                    wait = min(300.0, max(wait, float(retry_after)))
                log.warning("%s for %s; waiting %.0fs before retrying", last_reason, url, wait)
                self._sleep(wait)
        raise FetchError(url, last_reason)

    def _throttle(self) -> None:
        delay = max(random.uniform(self.cfg.min_delay, self.cfg.max_delay), self.crawl_delay)
        if self._last_request_at is not None:
            remaining = self._last_request_at + delay - self._clock()
            if remaining > 0:
                self._sleep(remaining)
        self._last_request_at = self._clock()
