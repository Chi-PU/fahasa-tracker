-- DATA ANALYSIS: business questions. Run these in the SQL editor, NOT inside the pipeline:
-- a pipeline's transformations folder only accepts code that creates tables.
-- Run the pipeline (databricks/pipeline.sql) first, so the tables below exist.

-- 1. How do categories compare on price, promotions and stock today?
SELECT *
FROM workspace.fahasa.gold_category_daily
WHERE snapshot_date = (SELECT max(snapshot_date) FROM workspace.fahasa.gold_category_daily)
ORDER BY pct_on_promotion DESC;

-- 2. Do bigger discounts go with better ranks? (1 = top of the list, so lower is better)
SELECT
  CASE WHEN discount_pct = 0 THEN '0: no discount'
       WHEN discount_pct < 15 THEN '1: under 15%'
       WHEN discount_pct < 25 THEN '2: 15 to 24%'
       ELSE '3: 25% or more' END AS discount_band,
  count(*)                       AS products,
  round(avg(rank), 1)            AS avg_rank
FROM workspace.fahasa.silver_listing
WHERE snapshot_date = (SELECT max(snapshot_date) FROM workspace.fahasa.silver_listing)
GROUP BY 1
ORDER BY 1;

-- 3. When a price drops, does the book climb? Needs a few weeks of data to mean anything.
SELECT
  CASE WHEN price_change_pct < 0 THEN 'price dropped'
       WHEN price_change_pct > 0 THEN 'price rose'
       ELSE 'no change' END      AS price_move,
  count(*)                       AS observations,
  round(avg(places_gained), 1)   AS avg_places_gained
FROM workspace.fahasa.gold_price_rank_change
GROUP BY 1
ORDER BY 1;

-- 4. Which current best-sellers have sold the most copies?
SELECT category_key, rank, title, publisher, sold_qty, est_sold_per_day
FROM workspace.fahasa.gold_book_sales
WHERE sold_qty IS NOT NULL
ORDER BY sold_qty DESC
LIMIT 10;

-- 5. Are the weekly best-sellers also the all-time best-sellers?
SELECT
  CASE WHEN rank <= 10 THEN '1: rank 1-10'
       WHEN rank <= 48 THEN '2: rank 11-48'
       ELSE '3: rank 49+' END    AS rank_band,
  count(sold_qty)                AS books_with_sales,
  round(median(sold_qty), 0)     AS median_sold
FROM workspace.fahasa.gold_book_sales
GROUP BY 1
ORDER BY 1;
