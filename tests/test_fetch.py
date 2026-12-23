import pytest

from fahasa_tracker.fetch import (
    BudgetExhausted, FetchError, PoliteFetcher, RobotsDisallowed, TooManyErrors,
)

from .conftest import ROBOTS, FakeClock, FakeSession, make_config

BASE = "https://www.fahasa.com"


def make_fetcher(cfg, pages, clock=None):
    clock = clock or FakeClock()
    session = FakeSession(pages)
    fetcher = PoliteFetcher(cfg, session=session, sleep=clock.sleep, clock=clock, robots_txt=ROBOTS)
    return fetcher, session, clock


def test_robots_and_host_rules(cfg):
    fetcher, _, _ = make_fetcher(cfg, {})
    assert fetcher.allowed(f"{BASE}/sach-trong-nuoc/van-hoc.html?order=num_orders&p=1")
    assert not fetcher.allowed(f"{BASE}/checkout/cart/")
    assert not fetcher.allowed("https://example.com/page.html")
    assert not fetcher.allowed("http://www.fahasa.com/page.html")


def test_disallowed_page_is_never_requested(cfg, tmp_path):
    fetcher, session, _ = make_fetcher(cfg, {})
    with pytest.raises(RobotsDisallowed):
        fetcher.get(f"{BASE}/customer/account/", tmp_path / "x.html.gz")
    assert session.calls == []


def test_archive_is_reused_instead_of_refetching(cfg, tmp_path):
    url = f"{BASE}/a.html"
    fetcher, session, _ = make_fetcher(cfg, {url: "<html>xin chào</html>"})
    first = fetcher.get(url, tmp_path / "raw" / "a.html.gz")
    second = fetcher.get(url, tmp_path / "raw" / "a.html.gz")
    assert session.calls == [url]
    assert not first.from_cache and second.from_cache
    assert second.html == "<html>xin chào</html>"


def test_requests_are_spaced_out(cfg, tmp_path):
    pages = {f"{BASE}/{i}.html": "ok" for i in range(3)}
    fetcher, _, clock = make_fetcher(cfg, pages)
    for i in range(3):
        fetcher.get(f"{BASE}/{i}.html", tmp_path / f"{i}.gz")
    # the first request goes straight out; each later one waits the 3 s minimum
    assert clock.sleeps == [3.0, 3.0]


def test_request_cap(tmp_path):
    cfg = make_config(tmp_path, max_requests=1)
    fetcher, _, _ = make_fetcher(cfg, {f"{BASE}/a.html": "a", f"{BASE}/b.html": "b"})
    fetcher.get(f"{BASE}/a.html", tmp_path / "a.gz")
    with pytest.raises(BudgetExhausted):
        fetcher.get(f"{BASE}/b.html", tmp_path / "b.gz")


def test_server_error_is_retried_with_backoff(cfg, tmp_path):
    url = f"{BASE}/a.html"
    fetcher, session, clock = make_fetcher(cfg, {url: [503, "fine"]})
    page = fetcher.get(url, tmp_path / "a.gz")
    assert page.html == "fine" and len(session.calls) == 2
    assert 10.0 in clock.sleeps


def test_not_found_raises_and_is_not_archived(cfg, tmp_path):
    fetcher, _, _ = make_fetcher(cfg, {})
    with pytest.raises(FetchError):
        fetcher.get(f"{BASE}/missing.html", tmp_path / "m.gz")
    assert not (tmp_path / "m.gz").exists()


def test_stops_after_consecutive_errors(cfg, tmp_path):
    fetcher, _, _ = make_fetcher(cfg, {})
    for i in range(cfg.stop_after_errors - 1):
        with pytest.raises(FetchError):
            fetcher.get(f"{BASE}/{i}.html", tmp_path / f"{i}.gz")
    with pytest.raises(TooManyErrors):
        fetcher.get(f"{BASE}/last.html", tmp_path / "last.gz")
