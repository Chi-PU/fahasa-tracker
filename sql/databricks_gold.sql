-- Databricks SQL version of warehouse.sql: gold tables built from the bronze Delta tables.
-- Run by `python -m fahasa_tracker databricks-sync` after each upload, one statement at a time.
-- Keep it in step with warehouse.sql: tests/test_databricks.py runs both and compares the results.

-- One row per calendar day between the first and last snapshot.
CREATE OR REPLACE TABLE dim_date
COMMENT 'One row per calendar day between the first and last snapshot'
AS
WITH bounds AS (
    SELECT min(snapshot_date) AS first_day, max(snapshot_date) AS last_day
    FROM bronze_listing
),
days AS (
    SELECT explode(sequence(first_day, last_day, INTERVAL 1 DAY)) AS d
    FROM bounds
)
SELECT
    CAST(d AS DATE)                 AS date_key,
    year(d)                         AS year,
    month(d)                        AS month,
    day(d)                          AS day,
    date_format(d, 'yyyy-MM')       AS year_month,
    weekofyear(d)                   AS iso_week,
    weekday(d) + 1                  AS iso_weekday,
    date_format(d, 'EEEE')          AS weekday_name,
    weekday(d) >= 5                 AS is_weekend
FROM days;

-- One row per tracked category.
CREATE OR REPLACE TABLE dim_category
COMMENT 'One row per tracked category'
AS
SELECT category_key, category_name, category_url
FROM bronze_category;

-- One row per product ever listed. Descriptive fields come from its latest product page.
CREATE OR REPLACE TABLE dim_product
COMMENT 'One row per product ever listed, described by its latest product page'
AS
WITH latest_detail AS (
    SELECT *
    FROM bronze_product
    QUALIFY row_number() OVER (PARTITION BY product_id ORDER BY snapshot_date DESC, loaded_at DESC) = 1
),
latest_listing AS (
    SELECT product_id, title, url
    FROM bronze_listing
    WHERE product_id IS NOT NULL
    QUALIFY row_number() OVER (PARTITION BY product_id ORDER BY snapshot_date DESC, position) = 1
),
seen AS (
    SELECT product_id,
           min(snapshot_date)            AS first_seen,
           max(snapshot_date)            AS last_seen,
           count(DISTINCT snapshot_date) AS days_listed
    FROM bronze_listing
    WHERE product_id IS NOT NULL
    GROUP BY product_id
)
SELECT
    s.product_id,
    coalesce(d.name, l.title)     AS title,
    coalesce(d.url, l.url)        AS url,
    d.sku,
    d.author,
    d.translator,
    d.publisher,
    d.supplier,
    d.publish_year,
    d.pages,
    d.weight_g,
    d.cover_type,
    d.language,
    d.category_path,
    d.category_leaf,
    s.first_seen,
    s.last_seen,
    s.days_listed,
    d.product_id IS NOT NULL      AS has_details
FROM seen s
LEFT JOIN latest_detail d ON d.product_id = s.product_id
LEFT JOIN latest_listing l ON l.product_id = s.product_id;

-- One row per product, per category, per day: its rank and listed price that day.
CREATE OR REPLACE TABLE fact_daily_listing
COMMENT 'One row per product, per category, per day: rank and listed price'
AS
WITH dedup AS (
    SELECT *
    FROM bronze_listing
    WHERE product_id IS NOT NULL
    QUALIFY row_number() OVER (
        PARTITION BY snapshot_date, category_key, sort_order, product_id ORDER BY position) = 1
),
ranked AS (
    SELECT *,
           row_number() OVER (PARTITION BY snapshot_date, category_key, sort_order
                              ORDER BY position) AS rank
    FROM dedup
)
SELECT
    l.snapshot_date                                         AS date_key,
    l.category_key,
    l.sort_order,
    l.product_id,
    l.rank,
    l.position,
    lag(l.rank) OVER w                                      AS prev_rank,
    -- The brackets matter: Databricks reads "w - l" after OVER as one name, w-l.
    (lag(l.rank) OVER w) - l.rank                           AS rank_change,
    lag(l.snapshot_date) OVER w                             AS prev_date,
    l.price,
    l.original_price,
    coalesce(l.discount_pct, 0)                             AS discount_pct,
    l.original_price IS NOT NULL AND l.price < l.original_price AS on_promotion,
    l.rating_avg,
    l.in_stock,
    l.stock_label,
    -- "Sắp Có Hàng" (coming soon) marks pre-orders, which are not the same as sold-out books.
    CASE WHEN l.stock_label IS NULL                THEN 'in_stock'
         WHEN lower(l.stock_label) = 'sắp có hàng' THEN 'pre_order'
         WHEN lower(l.stock_label) = 'hết hàng'    THEN 'out_of_stock'
         ELSE 'other' END                                   AS stock_status,
    l.is_trending
FROM ranked l
WINDOW w AS (PARTITION BY l.category_key, l.sort_order, l.product_id ORDER BY l.snapshot_date);

-- One row per product per day it had its product page read.
CREATE OR REPLACE TABLE fact_product_daily
COMMENT 'One row per product per day its page was read: stock, reviews and units sold'
AS
SELECT
    snapshot_date                                           AS date_key,
    product_id,
    price,
    original_price,
    CASE WHEN original_price > 0
         THEN round(100 * (1 - price / original_price), 1) ELSE 0 END AS discount_pct,
    availability,
    in_stock,
    CASE WHEN availability IS NULL                 THEN NULL
         WHEN availability = 'InStock'             THEN 'in_stock'
         WHEN availability = 'PreOrder'            THEN 'pre_order'
         WHEN availability IN ('OutOfStock', 'SoldOut') THEN 'out_of_stock'
         ELSE 'other' END                                   AS stock_status,
    rating_value,
    review_count,
    sold_qty,
    sold_step,
    lag(snapshot_date) OVER w                               AS prev_date,
    datediff(snapshot_date, lag(snapshot_date) OVER w)      AS days_since_prev,
    sold_qty - lag(sold_qty) OVER w                         AS sold_delta,
    review_count - lag(review_count) OVER w                 AS reviews_delta,
    CASE WHEN sold_qty >= lag(sold_qty) OVER w
         THEN (sold_qty - lag(sold_qty) OVER w)
              / datediff(snapshot_date, lag(snapshot_date) OVER w)
    END                                                     AS est_units_per_day
FROM bronze_product
WINDOW w AS (PARTITION BY product_id ORDER BY snapshot_date);
