"""Each quality check must catch the problem it is named after."""
from datetime import date, datetime

import pytest

from fahasa_tracker import db, quality

D = date(2026, 12, 20)


@pytest.fixture
def con():
    c = db.connect(":memory:")
    yield c
    c.close()


def listing(con, rank, pid, price=100000, original=None, discount=None, title="Sách", day=D,
            cat="van-hoc", page_no=1):
    con.execute(
        "INSERT INTO stg_listing VALUES (?, ?, 'num_orders', ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, TRUE, FALSE, 1, ?)",
        [day, cat, page_no, rank, pid, title, f"https://www.fahasa.com/{pid}.html", price, original,
         discount, datetime.now()],
    )


def product(con, pid, day=D, sold=100, step=1, publisher="NXB A", price=100000):
    con.execute(
        """INSERT INTO stg_product (snapshot_date, product_id, name, publisher, price, sold_qty,
                                    sold_step, loaded_at) VALUES (?, ?, 'x', ?, ?, ?, ?, ?)""",
        [day, pid, publisher, price, sold, step, datetime.now()],
    )


def failures(con, day=D):
    return {r.check.name: r.failed_rows for r in quality.run_checks(con, day) if not r.passed}


def test_clean_day_passes(con):
    listing(con, 1, 1, 80000, 100000, 20)
    listing(con, 2, 2, 50000)
    product(con, 1, price=80000)
    assert failures(con) == {}


@pytest.mark.parametrize("kwargs, check", [
    (dict(price=None), "missing_price"),
    (dict(price=0), "missing_price"),
    (dict(price=120000, original=100000), "price_above_original"),
    (dict(price=5000, original=100000, discount=95), "discount_out_of_range"),
    (dict(price=80000, original=100000, discount=35), "discount_mismatch"),
    (dict(title=""), "missing_identity"),
])
def test_bad_listing_values_are_caught(con, kwargs, check):
    listing(con, 1, 1, **kwargs)
    assert check in failures(con)


def test_duplicates_are_caught(con):
    listing(con, 1, 1)
    listing(con, 2, 1)   # same product twice
    listing(con, 2, 3)   # position 2 twice
    f = failures(con)
    assert f["duplicate_listing"] == 1 and f["duplicate_position"] == 1


def test_small_page_overlap_is_only_a_warning(con):
    """Fahasa often repeats a few books from the bottom of page 1 at the top of page 2."""
    for pos in range(1, 5):
        listing(con, pos, pos)
    listing(con, 5, 4, page_no=2)
    for pos in range(6, 9):
        listing(con, pos, pos, page_no=2)
    f = failures(con)
    assert f["duplicate_listing"] == 1 and "repeated_category_page" not in f


def test_missing_sold_counters_are_flagged(con):
    for pid in range(1, 10):
        product(con, pid)
    product(con, 10, sold=None)
    assert "sold_counter_missing" not in failures(con)  # 1 of 10: a new book with no sales yet
    product(con, 11, sold=None)
    product(con, 12, sold=None)
    assert "sold_counter_missing" in failures(con)      # 3 of 12


def test_unknown_cards_and_short_pages_are_flagged(con):
    listing(con, 1, 1)
    for page_no, cards, unknown in ((1, 40, 2), (2, 48, 0)):
        db.record_raw_page(con, D, f"p{page_no}.html.gz", "category", "u", run_id=1,
                           from_cache=False, category_key="van-hoc", sort_order="num_orders",
                           page_no=page_no, page_size=48, card_count=cards, unknown_cards=unknown)
    listing(con, 49, 2, page_no=2)
    f = failures(con)
    assert f["unknown_cards"] == 1 and f["short_category_page"] == 1


def test_volume_drop_against_history(con):
    for i in range(10):
        listing(con, i + 1, i + 1, day=date(2026, 12, 19))
    listing(con, 1, 1)
    assert failures(con)["listing_volume_drop"] == 1


def test_fetched_page_without_rows_is_caught(con):
    db.record_raw_page(con, D, "x.html.gz", "category", "u", run_id=1, from_cache=False,
                       category_key="van-hoc", sort_order="num_orders", page_no=1, page_size=48)
    assert failures(con)["category_page_without_rows"] == 1


def test_sold_counter_going_down_is_flagged_beyond_rounding(con):
    listing(con, 1, 1)
    listing(con, 2, 2)
    product(con, 1, day=date(2026, 12, 19), sold=16400, step=100)
    product(con, 1, sold=16300, step=100)          # within rounding: fine
    product(con, 2, day=date(2026, 12, 19), sold=900)
    product(con, 2, sold=700)                      # real drop
    assert failures(con) == {"sold_counter_decreased": 1}


def test_results_are_stored(con):
    listing(con, 1, 1, price=None)
    quality.run_checks(con, D, run_id=7)
    stored = con.execute("SELECT count(*), sum(failed_rows) FROM dq_results WHERE run_id = 7").fetchone()
    assert stored == (len(quality.CHECKS), 1)
