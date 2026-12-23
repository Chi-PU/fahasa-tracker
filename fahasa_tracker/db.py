"""DuckDB storage: schema setup, idempotent loads, run log and warehouse build."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

from .config import PROJECT_ROOT, Category
from .parse import Listing, ProductDetail

SQL_DIR = PROJECT_ROOT / "sql"
WAREHOUSE_TABLES = ("dim_date", "dim_category", "dim_product", "fact_daily_listing", "fact_product_daily")


def connect(db_path: Path | str) -> duckdb.DuckDBPyConnection:
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute((SQL_DIR / "schema.sql").read_text(encoding="utf-8"))
    return con


def sync_categories(con, categories: tuple[Category, ...], base_url: str) -> None:
    for c in categories:
        con.execute(
            "INSERT OR REPLACE INTO ref_category VALUES (?, ?, ?)",
            [c.key, c.name, f"{base_url}{c.path}"],
        )


# ---- run log -------------------------------------------------------------------------------
def start_run(con, snapshot_date: date) -> int:
    run_id = con.execute("SELECT nextval('seq_run_id')").fetchone()[0]
    con.execute(
        "INSERT INTO etl_runs (run_id, snapshot_date, started_at, status) VALUES (?, ?, ?, 'running')",
        [run_id, snapshot_date, datetime.now()],
    )
    return run_id


def finish_run(con, run_id: int, **fields) -> None:
    fields["finished_at"] = datetime.now()
    cols = ", ".join(f"{k} = ?" for k in fields)
    con.execute(f"UPDATE etl_runs SET {cols} WHERE run_id = ?", [*fields.values(), run_id])


def record_raw_page(con, snapshot_date: date, raw_path: str, kind: str, url: str, *, run_id: int,
                    from_cache: bool, category_key=None, sort_order=None, page_no=None,
                    page_size=None, product_id=None, card_count=None, unknown_cards=None) -> None:
    con.execute(
        """INSERT OR REPLACE INTO raw_pages
           (snapshot_date, raw_path, kind, url, category_key, sort_order, page_no, page_size,
            product_id, card_count, unknown_cards, from_cache, recorded_at, run_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [snapshot_date, raw_path, kind, url, category_key, sort_order, page_no, page_size,
         product_id, card_count, unknown_cards, from_cache, datetime.now(), run_id],
    )


# ---- staging loads (delete-then-insert, so re-running a day never duplicates rows) ---------
def load_listings(con, snapshot_date: date, category_key: str, sort_order: str, page_no: int,
                  listings: list[Listing], run_id: int) -> int:
    con.execute(
        "DELETE FROM stg_listing WHERE snapshot_date = ? AND category_key = ? AND sort_order = ? AND page_no = ?",
        [snapshot_date, category_key, sort_order, page_no],
    )
    now = datetime.now()
    rows = [
        [snapshot_date, category_key, sort_order, page_no, x.position, x.product_id, x.title, x.url,
         x.price, x.original_price, x.discount_pct, x.rating_avg, x.stock_label, x.in_stock,
         x.is_trending, run_id, now]
        for x in listings
    ]
    if rows:
        con.executemany(
            "INSERT INTO stg_listing VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
        )
    return len(rows)


def load_product(con, snapshot_date: date, d: ProductDetail, run_id: int) -> None:
    con.execute(
        "DELETE FROM stg_product WHERE snapshot_date = ? AND product_id = ?",
        [snapshot_date, d.product_id],
    )
    con.execute(
        "INSERT INTO stg_product VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [snapshot_date, d.product_id, d.url, d.name, d.sku, d.author, d.translator, d.publisher,
         d.supplier, d.publish_year, d.pages, d.weight_g, d.cover_type, d.package_size, d.language,
         d.category_path, d.category_leaf, d.price, d.original_price, d.availability, d.in_stock,
         d.rating_value, d.review_count, d.sold_text, d.sold_qty, d.sold_step,
         json.dumps(d.attributes, ensure_ascii=False), run_id, datetime.now()],
    )


# ---- choosing which product pages to read ----------------------------------------------------
def detail_targets(con, snapshot_date: date, top_n: int, refresh_days: int,
                   max_other: int) -> list[tuple[int, str]]:
    """Product pages to read today, for units sold, stock and book details.

    Every book in the top N of a category, plus up to max_other of the rest: never-read books
    first, then those last read refresh_days or more days ago. Only earlier days count as read,
    so running a day twice picks the same books and reuses their saved pages.
    """
    return con.execute(
        """
        WITH today AS (
            SELECT product_id, arg_min(url, position) AS url, min(position) AS best_position
            FROM stg_listing
            WHERE snapshot_date = $day AND product_id IS NOT NULL
            GROUP BY product_id
        ),
        last_read AS (
            SELECT product_id, max(snapshot_date) AS read_on
            FROM stg_product WHERE snapshot_date < $day
            GROUP BY product_id
        ),
        others AS (
            SELECT t.product_id
            FROM today t LEFT JOIN last_read r ON r.product_id = t.product_id
            WHERE t.best_position > $top_n AND (r.read_on IS NULL OR r.read_on <= $due)
            ORDER BY r.read_on NULLS FIRST, t.best_position, t.product_id
            LIMIT $max_other
        )
        SELECT product_id, url
        FROM today
        WHERE best_position <= $top_n OR product_id IN (SELECT product_id FROM others)
        ORDER BY best_position, product_id
        """,
        {"day": snapshot_date, "due": snapshot_date - timedelta(days=refresh_days),
         "top_n": top_n, "max_other": max_other},
    ).fetchall()


# ---- warehouse and exports --------------------------------------------------------------------
def build_warehouse(con) -> None:
    con.execute((SQL_DIR / "warehouse.sql").read_text(encoding="utf-8"))


def export_tables(con, export_dir: Path, fmt: str = "parquet") -> list[Path]:
    export_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for table in WAREHOUSE_TABLES:
        path = export_dir / f"{table}.{fmt}"
        options = "FORMAT PARQUET" if fmt == "parquet" else "FORMAT CSV, HEADER"
        con.execute(f"COPY {table} TO '{path.as_posix()}' ({options})")
        paths.append(path)
    return paths
