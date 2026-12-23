"""End-to-end runs against canned pages: extract -> archive -> load -> warehouse -> checks."""
from datetime import date, timedelta

import duckdb

from fahasa_tracker import db, pipeline
from fahasa_tracker.fetch import PoliteFetcher

from .conftest import ROBOTS, FakeClock, FakeSession, card, category_page, make_config, product_page

DAY1, DAY2 = date(2026, 12, 20), date(2026, 12, 21)


def site(cfg, day: int = 1) -> dict:
    """Two categories. Day 2: book 11 sells more, gets a deeper discount and climbs to #1;
    book 12 sells out, 13 becomes a pre-order and 20 gets a label we have never seen."""
    vh, tn = cfg.categories
    if day == 1:
        vh1 = [card(10, "Mười", "100.000", "125.000", 20), card(11, "Mười Một", "80.000", "100.000", 20),
               card(12, "Mười Hai", "50.000")]
        sold = {10: "2.5k", 11: "1.2k", 12: "300", 13: "90", 20: "5k"}
        label, availability = {}, {}
    else:
        vh1 = [card(11, "Mười Một", "60.000", "100.000", 40), card(10, "Mười", "100.000", "125.000", 20),
               card(12, "Mười Hai", "50.000", stock="Hết hàng")]
        sold = {10: "2.6k", 11: "1.9k", 12: "300", 13: "95", 20: "5.1k"}
        label = {13: "Sắp Có Hàng", 20: "Nhãn Mới"}
        availability = {12: "OutOfStock", 13: "PreOrder", 20: "Discontinued"}
    pages = {
        cfg.category_url(vh, 1): category_page(vh1),
        cfg.category_url(vh, 2): category_page([card(13, "Mười Ba", "40.000", stock=label.get(13))]),
        cfg.category_url(tn, 1): category_page([card(20, "Hai Mươi", "30.000", trending=True, stock=label.get(20))]),
    }
    for pid, qty in sold.items():
        pages[f"https://www.fahasa.com/book-{pid}.html"] = product_page(
            pid, f"Sách {pid}", 50000, sold=qty, availability=availability.get(pid, "InStock"))
    return pages


def run(cfg, day_date, pages):
    clock = FakeClock()
    session = FakeSession(pages)
    fetcher = PoliteFetcher(cfg, session=session, sleep=clock.sleep, clock=clock, robots_txt=ROBOTS)
    code = pipeline.run_daily(cfg, day_date, fetcher=fetcher)
    return code, session


def query(cfg, sql, params=None):
    con = duckdb.connect(str(cfg.db_path), read_only=True)
    try:
        return con.execute(sql, params or []).fetchall()
    finally:
        con.close()


def test_full_run_loads_staging_and_warehouse(tmp_path):
    cfg = make_config(tmp_path, detail_top_n=1, max_other_products=10)
    code, session = run(cfg, DAY1, site(cfg))
    assert code == pipeline.EXIT_OK

    # van-hoc page 1 is full (3 of 3), so page 2 is read; thieu-nhi page 1 is short, so it stops.
    assert sum("order=" in u for u in session.calls) == 3
    assert query(cfg, "SELECT count(*) FROM stg_listing")[0][0] == 5
    assert query(cfg, "SELECT max(position) FROM stg_listing WHERE category_key = 'van-hoc'")[0][0] == 4
    assert query(cfg, "SELECT card_count FROM raw_pages WHERE kind = 'category' ORDER BY raw_path") == [
        (1,), (3,), (1,)]
    assert query(cfg, "SELECT count(*) FROM stg_product")[0][0] == 5
    assert query(cfg, "SELECT count(*) FROM dim_product WHERE has_details")[0][0] == 5
    assert query(cfg, "SELECT status, dq_errors FROM etl_runs")[0] == ("success", 0)
    assert (tmp_path / "data" / "raw" / "2026-12-20" / "product" / "10.html.gz").exists()


def test_rerunning_a_day_uses_the_archive_and_does_not_duplicate(tmp_path):
    cfg = make_config(tmp_path)
    run(cfg, DAY1, site(cfg))
    code, session = run(cfg, DAY1, site(cfg))
    assert code == pipeline.EXIT_OK
    assert session.calls == []  # everything came from the raw archive
    assert query(cfg, "SELECT count(*) FROM stg_listing")[0][0] == 5
    assert query(cfg, "SELECT count(*) FROM fact_daily_listing")[0][0] == 5


def test_second_day_produces_changes(tmp_path):
    cfg = make_config(tmp_path, detail_top_n=3, max_other_products=10)
    run(cfg, DAY1, site(cfg, 1))
    run(cfg, DAY2, site(cfg, 2))

    rank_row = query(cfg, """SELECT prev_rank, rank, rank_change, discount_pct, on_promotion
                             FROM fact_daily_listing WHERE product_id = 11 AND date_key = ?""", [DAY2])
    assert rank_row == [(2, 1, 1, 40.0, True)]

    sold_row = query(cfg, """SELECT sold_delta, days_since_prev, est_units_per_day
                             FROM fact_product_daily WHERE product_id = 11 AND date_key = ?""", [DAY2])
    assert sold_row == [(700, 1, 700.0)]

    stock = query(cfg, "SELECT in_stock, stock_label FROM fact_daily_listing WHERE product_id = 12 AND date_key = ?",
                  [DAY2])
    assert stock == [(False, "Hết hàng")]
    assert query(cfg, "SELECT count(*) FROM dim_date")[0][0] == 2


def test_pre_orders_are_not_counted_as_sold_out(tmp_path):
    cfg = make_config(tmp_path, detail_top_n=3, max_other_products=10)
    run(cfg, DAY1, site(cfg, 1))
    run(cfg, DAY2, site(cfg, 2))
    expected = [(10, "in_stock"), (11, "in_stock"), (12, "out_of_stock"), (13, "pre_order"), (20, "other")]
    for table in ("fact_daily_listing", "fact_product_daily"):
        sql = f"SELECT product_id, stock_status FROM {table} WHERE date_key = ? ORDER BY 1"
        assert query(cfg, sql, [DAY2]) == expected, table
        assert {s for _, s in query(cfg, sql, [DAY1])} == {"in_stock"}, table


def test_other_products_are_capped_and_backlog_continues(tmp_path):
    cfg = make_config(tmp_path, detail_top_n=0, max_other_products=2)
    run(cfg, DAY1, site(cfg, 1))
    assert query(cfg, "SELECT count(*) FROM stg_product")[0][0] == 2
    run(cfg, DAY2, site(cfg, 2))
    assert query(cfg, "SELECT count(DISTINCT product_id) FROM stg_product")[0][0] == 4


def test_top_books_do_not_use_up_the_allowance_for_others(tmp_path):
    cfg = make_config(tmp_path, detail_top_n=1, max_other_products=1)
    run(cfg, DAY1, site(cfg, 1))
    # Books 10 and 20 lead their categories; book 11 is the next one down.
    assert query(cfg, "SELECT product_id FROM stg_product ORDER BY 1") == [(10,), (11,), (20,)]


def test_other_products_wait_for_the_refresh_interval(tmp_path):
    cfg = make_config(tmp_path, detail_top_n=1, detail_refresh_days=3)
    day = [DAY1 + timedelta(days=n) for n in range(4)]
    for d in day:
        run(cfg, d, site(cfg, 1))
    reads = dict(query(cfg, "SELECT snapshot_date, count(*) FROM stg_product GROUP BY 1"))
    assert [reads[d] for d in day] == [5, 2, 2, 5]  # everything, then only the leaders, then all again


def test_repeated_pages_fail_the_duplicate_check(tmp_path):
    """If the site ignored ?p=2 and served page 1 again, the run must not pass quietly."""
    cfg = make_config(tmp_path)
    pages = site(cfg)
    vh = cfg.categories[0]
    pages[cfg.category_url(vh, 2)] = pages[cfg.category_url(vh, 1)]
    code, _ = run(cfg, DAY1, pages)
    assert code == pipeline.EXIT_PARTIAL
    failed = dict(query(cfg, "SELECT check_name, failed_rows FROM dq_results WHERE failed_rows > 0"))
    assert failed["repeated_category_page"] == 1
    assert failed["duplicate_listing"] == 3


def test_site_down_marks_run_failed(tmp_path):
    cfg = make_config(tmp_path, stop_after_errors=2)
    code, _ = run(cfg, DAY1, {})
    assert code == pipeline.EXIT_FAILED
    assert query(cfg, "SELECT status FROM etl_runs")[0][0] == "failed"


def test_reparse_rebuilds_from_archive(tmp_path):
    cfg = make_config(tmp_path)
    run(cfg, DAY1, site(cfg))
    con = db.connect(cfg.db_path)
    con.execute("DELETE FROM stg_listing")
    con.close()
    assert pipeline.reparse(cfg, DAY1) == pipeline.EXIT_OK
    assert query(cfg, "SELECT count(*) FROM stg_listing")[0][0] == 5


def test_export_writes_parquet(tmp_path):
    cfg = make_config(tmp_path)
    run(cfg, DAY1, site(cfg))
    con = db.connect(cfg.db_path)
    paths = db.export_tables(con, cfg.export_dir)
    n = con.execute(f"SELECT count(*) FROM '{(cfg.export_dir / 'fact_daily_listing.parquet').as_posix()}'").fetchone()[0]
    con.close()
    assert len(paths) == 5 and n == 5
