-- Star schema rebuilt from staging after every run (full refresh: the data is small).
-- Grain of each table is stated above it.

-- One row per tracked category.
CREATE OR REPLACE TABLE dim_category AS
SELECT category_key, category_name, category_url
FROM ref_category;

-- One row per calendar day between the first and last snapshot.
CREATE OR REPLACE TABLE dim_date AS
WITH bounds AS (
    SELECT coalesce(min(snapshot_date), current_date) AS first_day,
           coalesce(max(snapshot_date), current_date) AS last_day
    FROM stg_listing
)
SELECT
    CAST(d AS DATE)                      AS date_key,
    year(d)                              AS year,
    month(d)                             AS month,
    day(d)                               AS day,
    strftime(d, '%Y-%m')                 AS year_month,
    weekofyear(d)                        AS iso_week,
    isodow(d)                            AS iso_weekday,   -- 1 = Monday
    dayname(d)                           AS weekday_name,
    isodow(d) >= 6                       AS is_weekend
FROM bounds,
     range(CAST(first_day AS TIMESTAMP), CAST(last_day AS TIMESTAMP) + INTERVAL 1 DAY, INTERVAL 1 DAY) AS t(d);

-- One row per product ever listed. Descriptive fields come from its latest product page.
CREATE OR REPLACE TABLE dim_product AS
WITH latest_detail AS (
    SELECT *
    FROM stg_product
    QUALIFY row_number() OVER (PARTITION BY product_id ORDER BY snapshot_date DESC, loaded_at DESC) = 1
),
latest_listing AS (
    SELECT product_id, title, url
    FROM stg_listing
    WHERE product_id IS NOT NULL
    QUALIFY row_number() OVER (PARTITION BY product_id ORDER BY snapshot_date DESC, position) = 1
),
seen AS (
    SELECT product_id,
           min(snapshot_date)            AS first_seen,
           max(snapshot_date)            AS last_seen,
           count(DISTINCT snapshot_date) AS days_listed
    FROM stg_listing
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
LEFT JOIN latest_detail d USING (product_id)
LEFT JOIN latest_listing l USING (product_id);

-- One row per product, per category, per day: its rank and listed price that day.
-- rank counts products only; position is the raw spot on the page (series links included).
CREATE OR REPLACE TABLE fact_daily_listing AS
WITH dedup AS (
    SELECT *
    FROM stg_listing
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
    lag(l.rank) OVER w - l.rank                             AS rank_change,  -- positive = moved up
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

-- One row per product per day it had its product page read:
-- stock, reviews and the units-sold counter, with day-over-day changes.
CREATE OR REPLACE TABLE fact_product_daily AS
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
    date_diff('day', lag(snapshot_date) OVER w, snapshot_date) AS days_since_prev,
    sold_qty - lag(sold_qty) OVER w                         AS sold_delta,
    review_count - lag(review_count) OVER w                 AS reviews_delta,
    -- Units sold per day between two readings. NULL when the counter went down.
    -- The counter is rounded (see sold_step), so small changes are noise.
    CASE WHEN sold_qty >= lag(sold_qty) OVER w
         THEN (sold_qty - lag(sold_qty) OVER w)
              / date_diff('day', lag(snapshot_date) OVER w, snapshot_date)
    END                                                     AS est_units_per_day
FROM stg_product
WINDOW w AS (PARTITION BY product_id ORDER BY snapshot_date);
