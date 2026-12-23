"""Data quality checks on one snapshot day.

Each check is a query that returns the offending rows (first column = a readable key).
`error` checks mean the day's data should not be trusted; `warning` checks are worth a look.
Results are stored in dq_results so data quality can be tracked over time.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class Check:
    name: str
    severity: str  # error | warning
    description: str
    sql: str  # uses $d for the snapshot date


CHECKS: tuple[Check, ...] = (
    Check(
        "category_page_without_rows", "error",
        "A category page was fetched today but no products were parsed from it",
        """SELECT category_key || ' p' || page_no FROM raw_pages
           WHERE snapshot_date = $d AND kind = 'category'
           EXCEPT
           SELECT DISTINCT category_key || ' p' || page_no FROM stg_listing WHERE snapshot_date = $d""",
    ),
    Check(
        "listing_volume_drop", "error",
        "Today's listing rows are under half the median of the previous 7 snapshot days",
        """WITH daily AS (SELECT snapshot_date, count(*) AS n FROM stg_listing GROUP BY 1),
                hist AS (SELECT median(n) AS m FROM (
                    SELECT n FROM daily WHERE snapshot_date < $d ORDER BY snapshot_date DESC LIMIT 7))
           SELECT 'today ' || coalesce(t.n, 0) || ' vs median ' || h.m
           FROM hist h LEFT JOIN daily t ON t.snapshot_date = $d
           WHERE h.m IS NOT NULL AND coalesce(t.n, 0) < 0.5 * h.m""",
    ),
    Check(
        "missing_identity", "error",
        "Listing without a product id, title or link",
        """SELECT category_key || ' position ' || position FROM stg_listing
           WHERE snapshot_date = $d AND (product_id IS NULL OR coalesce(title, '') = '' OR url IS NULL)""",
    ),
    Check(
        "missing_price", "error",
        "Listing price missing or not positive",
        """SELECT product_id FROM stg_listing
           WHERE snapshot_date = $d AND (price IS NULL OR price <= 0)""",
    ),
    Check(
        "price_above_original", "error",
        "Selling price is higher than the crossed-out original price",
        """SELECT product_id FROM stg_listing
           WHERE snapshot_date = $d AND original_price IS NOT NULL AND price > original_price""",
    ),
    Check(
        "discount_out_of_range", "error",
        "Displayed discount below 0% or above 90%",
        """SELECT product_id || ' (' || discount_pct || '%)' FROM stg_listing
           WHERE snapshot_date = $d AND (discount_pct < 0 OR discount_pct > 90)""",
    ),
    Check(
        "discount_mismatch", "warning",
        "Displayed discount differs from the one computed from the two prices by over 2 points",
        """SELECT product_id || ' shown ' || discount_pct || '% vs '
                  || round(100 * (1 - price / original_price), 1) || '%'
           FROM stg_listing
           WHERE snapshot_date = $d AND discount_pct IS NOT NULL AND original_price > 0
             AND abs(discount_pct - 100 * (1 - price / original_price)) > 2""",
    ),
    Check(
        "repeated_category_page", "error",
        "Half or more of a page's products were already on an earlier page (the site repeated a page)",
        """SELECT category_key || ' p' || page_no || ': ' || count(*) FILTER (WHERE repeated)
                  || ' of ' || count(*) || ' repeated'
           FROM (SELECT category_key, sort_order, page_no,
                        page_no > min(page_no) OVER (PARTITION BY category_key, sort_order, product_id) AS repeated
                 FROM stg_listing WHERE snapshot_date = $d AND product_id IS NOT NULL)
           GROUP BY category_key, sort_order, page_no
           HAVING 2 * count(*) FILTER (WHERE repeated) >= count(*)""",
    ),
    Check(
        "duplicate_listing", "warning",
        "Same product listed twice in one category on one day (the warehouse keeps its best position)",
        """SELECT category_key || ' ' || product_id FROM stg_listing WHERE snapshot_date = $d
           GROUP BY category_key, sort_order, product_id HAVING count(*) > 1""",
    ),
    Check(
        "duplicate_position", "error",
        "Two products share a list position in one category on one day",
        """SELECT category_key || ' position ' || position FROM stg_listing WHERE snapshot_date = $d
           GROUP BY category_key, sort_order, position HAVING count(*) > 1""",
    ),
    Check(
        "unknown_cards", "warning",
        "Category page had cards of a layout the parser does not know (they were skipped)",
        """SELECT category_key || ' p' || page_no || ': ' || unknown_cards FROM raw_pages
           WHERE snapshot_date = $d AND kind = 'category' AND unknown_cards > 0""",
    ),
    Check(
        "short_category_page", "warning",
        "A category page that is not the last one had fewer cards than requested",
        """SELECT r.category_key || ' p' || r.page_no || ': ' || r.card_count || ' of ' || r.page_size
           FROM raw_pages r
           WHERE r.snapshot_date = $d AND r.kind = 'category' AND r.card_count < r.page_size
             AND r.page_no < (SELECT max(page_no) FROM raw_pages x WHERE x.snapshot_date = $d
                              AND x.kind = 'category' AND x.category_key = r.category_key)""",
    ),
    Check(
        "product_page_not_parsed", "warning",
        "A product page was fetched today but no product row was loaded from it",
        """SELECT product_id FROM raw_pages WHERE snapshot_date = $d AND kind = 'product'
           EXCEPT SELECT product_id FROM stg_product WHERE snapshot_date = $d""",
    ),
    Check(
        "product_missing_publisher", "warning",
        "Product page read without a publisher",
        """SELECT product_id FROM stg_product WHERE snapshot_date = $d AND publisher IS NULL""",
    ),
    Check(
        "product_price_differs_from_listing", "warning",
        "Product page price differs from its category-page price the same day (often a flash sale)",
        """SELECT DISTINCT p.product_id || ': ' || l.price || ' vs ' || p.price
           FROM stg_product p JOIN stg_listing l
             ON l.product_id = p.product_id AND l.snapshot_date = p.snapshot_date
           WHERE p.snapshot_date = $d AND p.price <> l.price""",
    ),
    Check(
        "sold_counter_missing", "warning",
        "Over 20% of the product pages read had no units-sold counter (possible layout change)",
        """SELECT count(*) FILTER (WHERE sold_qty IS NULL) || ' of ' || count(*) || ' pages'
           FROM stg_product WHERE snapshot_date = $d
           HAVING count(*) FILTER (WHERE sold_qty IS NULL) > 0.2 * count(*)""",
    ),
    Check(
        "sold_counter_decreased", "warning",
        "Units-sold counter fell since the previous reading by more than its rounding step",
        """WITH r AS (
               SELECT product_id, snapshot_date, sold_qty,
                      lag(sold_qty) OVER (PARTITION BY product_id ORDER BY snapshot_date) AS prev_qty,
                      greatest(coalesce(sold_step, 1),
                               coalesce(lag(sold_step) OVER (PARTITION BY product_id ORDER BY snapshot_date), 1)) AS step
               FROM stg_product)
           SELECT product_id || ': ' || prev_qty || ' -> ' || sold_qty FROM r
           WHERE snapshot_date = $d AND sold_qty < prev_qty - step""",
    ),
)


@dataclass
class CheckResult:
    check: Check
    failed_rows: int
    sample: list[str]

    @property
    def passed(self) -> bool:
        return self.failed_rows == 0


def run_checks(con, snapshot_date: date, run_id: int | None = None) -> list[CheckResult]:
    results = []
    con.execute("DELETE FROM dq_results WHERE snapshot_date = ? AND run_id IS NOT DISTINCT FROM ?",
                [snapshot_date, run_id])
    for check in CHECKS:
        rows = con.execute(check.sql, {"d": snapshot_date}).fetchall()
        sample = [str(r[0]) for r in rows[:5]]
        results.append(CheckResult(check, len(rows), sample))
        con.execute(
            "INSERT INTO dq_results VALUES (?, ?, ?, ?, ?, ?, ?)",
            [run_id, snapshot_date, check.name, check.severity, len(rows),
             "; ".join(sample) or None, datetime.now()],
        )
    return results


def summarize(results: list[CheckResult]) -> tuple[int, int]:
    errors = sum(1 for r in results if not r.passed and r.check.severity == "error")
    warnings = sum(1 for r in results if not r.passed and r.check.severity == "warning")
    return errors, warnings
