-- DATA ENGINEERING: a Databricks pipeline that turns bronze rows into clean and summary tables.
-- Paste into a new ETL pipeline (New > ETL Pipeline, language SQL), with
-- default catalog "workspace" and default schema "fahasa".
-- Input: bronze_listing and bronze_product, loaded by `python -m fahasa_tracker databricks-sync`.

-- SILVER: one clean row per product, per category, per day.
-- EXPECT rules are data quality checks; the pipeline page shows how many rows failed each one.
CREATE OR REFRESH MATERIALIZED VIEW silver_listing (
  CONSTRAINT has_product EXPECT (product_id IS NOT NULL) ON VIOLATION DROP ROW,
  CONSTRAINT valid_price EXPECT (price > 0) ON VIOLATION DROP ROW,
  CONSTRAINT price_not_above_original EXPECT (original_price IS NULL OR price <= original_price)
)
COMMENT 'One clean row per product, per category, per day'
AS
WITH dedup AS (
  SELECT *
  FROM bronze_listing
  WHERE sort_order = 'num_orders'
  QUALIFY row_number() OVER (
    PARTITION BY snapshot_date, category_key, product_id ORDER BY position) = 1
)
SELECT
  snapshot_date,
  category_key,
  product_id,
  title,
  row_number() OVER (PARTITION BY snapshot_date, category_key ORDER BY position) AS rank,
  price,
  original_price,
  coalesce(discount_pct, 0)     AS discount_pct,
  coalesce(discount_pct, 0) > 0 AS on_promotion,
  in_stock,
  -- "Sắp Có Hàng" (coming soon) marks pre-orders, which are not the same as sold-out books.
  CASE WHEN stock_label IS NULL                THEN 'in_stock'
       WHEN lower(stock_label) = 'sắp có hàng' THEN 'pre_order'
       WHEN lower(stock_label) = 'hết hàng'    THEN 'out_of_stock'
       ELSE 'other' END         AS stock_status
FROM dedup;

-- GOLD 1: one row per category per day, ready for a dashboard.
CREATE OR REFRESH MATERIALIZED VIEW gold_category_daily
COMMENT 'Daily price, promotion and stock summary per category'
AS
SELECT
  snapshot_date,
  category_key,
  count(*)                                                    AS products,
  round(avg(price), 0)                                        AS avg_price,
  round(100 * avg(CASE WHEN on_promotion THEN 1 ELSE 0 END), 1) AS pct_on_promotion,
  round(avg(CASE WHEN on_promotion THEN discount_pct END), 1) AS avg_discount_when_promoted,
  round(100 * avg(CASE WHEN stock_status = 'pre_order' THEN 1 ELSE 0 END), 1)    AS pct_pre_order,
  round(100 * avg(CASE WHEN stock_status = 'out_of_stock' THEN 1 ELSE 0 END), 1) AS pct_out_of_stock
FROM silver_listing
GROUP BY snapshot_date, category_key;

-- GOLD 2: how each product's price and rank moved since the last day it was listed.
CREATE OR REFRESH MATERIALIZED VIEW gold_price_rank_change
COMMENT 'Price and rank change per product since its previous listing'
AS
WITH with_previous AS (
  SELECT
    *,
    lag(snapshot_date) OVER w AS prev_date,
    lag(price) OVER w         AS prev_price,
    lag(rank) OVER w          AS prev_rank
  FROM silver_listing
  WINDOW w AS (PARTITION BY category_key, product_id ORDER BY snapshot_date)
)
SELECT
  snapshot_date,
  prev_date,
  category_key,
  product_id,
  title,
  price,
  round(100 * (price - prev_price) / prev_price, 1) AS price_change_pct,
  rank,
  prev_rank - rank                                  AS places_gained
FROM with_previous
WHERE prev_date IS NOT NULL;

-- SILVER 2: every reading of a book's units-sold counter ("Đã bán") from its product page.
-- Top-15 books are read daily, the others about every 3 days, so divide by days_since_prev.
-- sold_step is the counter's rounding: 100 when the page shows "16.4k", 1 when it shows "856".
CREATE OR REFRESH MATERIALIZED VIEW silver_book_sales (
  CONSTRAINT has_sold_count EXPECT (sold_qty IS NOT NULL) ON VIOLATION DROP ROW,
  CONSTRAINT counter_did_not_fall EXPECT (sold_since_prev IS NULL OR sold_since_prev >= 0)
)
COMMENT 'One row per book per day its product page was read: units sold so far and since last time'
AS
WITH readings AS (
  SELECT
    snapshot_date, product_id, name AS title, publisher, price, review_count, sold_qty, sold_step,
    lag(snapshot_date) OVER w AS prev_date,
    lag(sold_qty) OVER w      AS prev_sold
  FROM bronze_product
  WINDOW w AS (PARTITION BY product_id ORDER BY snapshot_date)
)
SELECT
  snapshot_date, product_id, title, publisher, price, review_count, sold_qty, sold_step,
  sold_qty - prev_sold                AS sold_since_prev,
  datediff(snapshot_date, prev_date)  AS days_since_prev,
  round((sold_qty - prev_sold) / datediff(snapshot_date, prev_date), 1) AS est_sold_per_day
FROM readings;

-- GOLD 3: today's best-sellers with their latest units sold, ready for a dashboard.
CREATE OR REFRESH MATERIALIZED VIEW gold_book_sales
COMMENT 'Books in the latest best-seller lists with their latest units-sold reading'
AS
WITH latest_sales AS (
  SELECT *
  FROM silver_book_sales
  QUALIFY row_number() OVER (PARTITION BY product_id ORDER BY snapshot_date DESC) = 1
)
SELECT
  l.category_key,
  l.rank,
  l.product_id,
  l.title,
  s.publisher,
  l.price,
  l.discount_pct,
  s.sold_qty,
  s.sold_step,
  s.est_sold_per_day,
  s.snapshot_date AS sold_read_on
FROM silver_listing l
LEFT JOIN latest_sales s ON s.product_id = l.product_id
WHERE l.snapshot_date = (SELECT max(snapshot_date) FROM silver_listing);

-- Next: gold_publisher_share, the share of best-sellers per publisher and category
-- (silver_listing joined to dim_product; publisher is empty until a book's page has been read).
