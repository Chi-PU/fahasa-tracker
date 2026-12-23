# Fahasa Bestseller & Pricing Tracker

A daily data pipeline that records how books rank, are priced, go out of stock and sell on
fahasa.com, Vietnam's largest bookstore chain. It builds a small star-schema warehouse
for analysis in SQL and Power BI, and a Databricks pipeline with bronze, silver and gold tables.

> **Independent personal project.** Not affiliated with, endorsed by or connected to FAHASA.
> It reads only public pages, slowly, and does not publish the collected data (see
> [Responsible collection](#responsible-collection)).

## Business questions

1. Do deeper discounts come before a jump in best-seller rank or sales?
2. Do pre-orders predict how well a book sells after release, and how often do best-sellers sell out?
3. Which publishers and suppliers dominate each category's best-seller list?
4. How do prices and promotions change around big sales periods (for example, Tết)?

## First look (23 December 2026)

Best-seller lists of 6 categories, 532 listings:

| Category | On promotion | Average discount | Pre-order |
|---|---|---|---|
| Economics, politics and law | 99% | 30% | 4% |
| Psychology and life skills | 100% | 29% | 9% |
| Literature | 97% | 27% | 5% |
| Children's books | 99% | 26% | 2% |
| Language learning | 100% | 24% | 3% |
| Manga and comics | 100% | 5% | 19% |

- **Almost every best-seller is discounted**, so the useful question is how *deep* a discount is, not
  whether there is one.
- **Manga stands out**: the smallest discounts and by far the most pre-orders. Upcoming volumes reach the
  best-seller list before release: the pre-order for *Detective Conan* volume 108 ranked 3rd.
- **No listed book was marked sold out.** The only stock label on the lists was *Sắp Có Hàng* (coming
  soon), and 24 of the 25 labelled books whose product pages were read were pre-orders. Sold-out books
  may simply drop off the lists, so this does not show that nothing sells out.

This is one day of data, so it is a starting point, not a conclusion. Trends need several weeks.

<!-- Chart to add: save it in docs/ and move this line out of the comment:
![Pre-orders by category](docs/pre_orders_by_category.png)
-->

## What it collects each day

| Source | Pages per day | Fields |
|---|---|---|
| Category pages sorted by *Bán Chạy Tuần* (weekly best-sellers) | 6 categories × 2 pages of 48 | list position, product id, title, price, original price, discount, rating, stock label, trending tag |
| Product pages: the top 15 of each category, every day | up to 90 | stock status, review count, average rating, **units sold** counter, price |
| Product pages: every other listed book, at least every 3 days | up to 180 | the same, plus (for all books) author, translator, publisher, supplier, year, pages, weight, cover, category path |

That is up to about 280 requests per run, spaced 3–6 seconds apart, so a run takes roughly 20 minutes.

## Pipeline

```mermaid
flowchart LR
    A[fahasa.com<br/>public pages] -->|polite fetch<br/>robots.txt, 3-6 s gaps| B[Raw layer<br/>gzip HTML by date]
    B -->|parse| C[Staging<br/>stg_listing, stg_product]
    C -->|SQL| D[Warehouse<br/>dim_* and fact_* tables]
    C --> E[Quality checks<br/>dq_results]
    D --> F[Parquet / CSV export]
    F --> G[Power BI dashboard]
    C -->|databricks-sync<br/>Parquet upload| I[Databricks<br/>volume, bronze tables]
    I -->|Databricks SQL| J[Star schema<br/>dim_* and fact_*]
    I -->|ETL pipeline| K[Silver and gold tables]
    H[Run log<br/>etl_runs] -.- C
```

The bronze, silver and gold steps running in Databricks (`databricks/pipeline.sql`):

![Databricks pipeline graph: two bronze tables feed two silver views and three gold views, all completed successfully](docs/pipeline.png)

- **Extract** (`fetch.py`): checks robots.txt, keeps a random 3–6 s gap between requests, retries
  server errors with backoff, stops after 5 failures in a row, and caps each run at 300 requests.
- **Raw layer**: every page is saved gzip-compressed under `data/raw/<date>/`. Re-running a day
  reads the saved pages instead of fetching again, and `reparse` rebuilds a day's tables from
  them after a parser fix. Pages older than 30 days are deleted; the parsed rows are kept.
- **Staging** (`parse.py`, `db.py`): pages are parsed into typed rows and loaded with
  delete-then-insert, so re-running a day never creates duplicates.
- **Warehouse** (`sql/warehouse.sql`): a star schema rebuilt after each run.
- **Quality checks** (`quality.py`): 17 checks after every run, stored in `dq_results`.
- **Run log**: every run is recorded in `etl_runs` with its status, counts and errors.
- **Databricks** (`databricks_sync.py`, optional): sends new days to a Databricks workspace and
  builds the same star schema there, plus silver and gold tables. See [Databricks](#databricks-optional).

Storage is [DuckDB](https://duckdb.org): one file, fast SQL analytics, no server to install.
The warehouse can be exported to Parquet, which Power BI reads directly.

## Setup (Windows, Python 3.11+)

```powershell
cd fahasa-tracker
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

## Usage

```powershell
# Today's snapshot: the daily job
.venv\Scripts\python -m fahasa_tracker run

# A small trial: one category, one page, 3 new product pages
.venv\Scripts\python -m fahasa_tracker run --categories van-hoc --pages 1 --detail-top-n 0 --max-other-products 3

.venv\Scripts\python -m fahasa_tracker status                  # recent runs and table sizes
.venv\Scripts\python -m fahasa_tracker check                   # quality checks for the latest day
.venv\Scripts\python -m fahasa_tracker reparse --date 2026-12-20   # rebuild a day from saved pages
.venv\Scripts\python -m fahasa_tracker export                  # warehouse -> data/export/*.parquet
.venv\Scripts\python -m fahasa_tracker export --format csv     # ... or CSV for Excel
```

Exit codes: `0` success, `2` partial (some pages failed or a quality check failed), `1` failed.
Logs are written to `logs/<date>.log`. Settings (categories, delays, limits) are in `config.toml`.

## Databricks (optional)

`databricks-sync` copies the parsed rows to a Databricks workspace and rebuilds the star schema
there as Delta tables. Collection stays on this computer, because Databricks Free Edition
restricts outbound internet access.

**Connect once:**

1. Create a [Databricks Free Edition](https://docs.databricks.com/aws/en/getting-started/free-edition)
   account (free, for non-commercial use) and copy your workspace address from the browser.
2. Install the Databricks CLI, then open a new terminal:

   ```powershell
   winget install Databricks.DatabricksCLI
   ```

3. Log in. A browser window opens; no password or token is stored in this project.

   ```powershell
   databricks auth login --host https://<your-workspace>.cloud.databricks.com --profile fahasa
   ```

**Then:**

```powershell
.venv\Scripts\python -m fahasa_tracker databricks-sync --dry-run   # list the days that would be sent
.venv\Scripts\python -m fahasa_tracker databricks-sync             # send them and rebuild the tables
```

Once that works, set `sync_after_run = true` in `config.toml` to sync after every daily run.

| Layer | Where in Databricks | Contents |
|---|---|---|
| Landing | volume `workspace.fahasa.landing` | One Parquet file per table per day |
| Bronze | `bronze_listing`, `bronze_product`, `bronze_category` | Parsed rows, as collected |
| Star schema | `dim_*`, `fact_*` | The warehouse tables below, built by `sql/databricks_gold.sql` |
| Silver | `silver_listing`, `silver_book_sales` | Clean rows and units-sold changes, with `EXPECT` quality rules |
| Gold | `gold_category_daily`, `gold_price_rank_change`, `gold_book_sales` | Summary tables for dashboards |

The silver and gold tables come from an ETL pipeline: in Databricks choose **New > ETL Pipeline**, set
the file's language to SQL, use catalog `workspace` and schema `fahasa`, and paste in
`databricks/pipeline.sql`. The questions in `databricks/analysis.sql` run in the SQL editor.

- **Only new or changed days are sent.** The local `cloud_sync` table records which run of each
  day was sent. Each day replaces itself, so sending it twice never creates duplicates.
- **Bad days are held back.** A day with quality *errors* is not sent until it is fixed.
- **Row counts are compared** after loading. If a step fails, the same days are sent next time.
- `databricks-sync --all` sends every day again, for example into a new workspace.
- Free Edition has a daily usage quota. If it runs out, the sync fails and catches up next time.

## Scheduling (Windows Task Scheduler)

Run once a day, at the same time each day:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Time 13:00
```

This creates the task **Fahasa Tracker (daily)**. It runs the tracker with `pythonw.exe`, so no
window opens, and it runs late if the PC was off at 13:00. To check or remove it:

```powershell
Get-ScheduledTaskInfo -TaskName "Fahasa Tracker (daily)"
Unregister-ScheduledTask -TaskName "Fahasa Tracker (daily)" -Confirm:$false
```

The task points at this folder. If you move the project, run `register_task.ps1` again.

## Data dictionary

Prices are in VND. Dates are the local date of the run (`snapshot_date` / `date_key`).

### Warehouse (star schema)

**`fact_daily_listing`**: one row per product, per category, per day.

| Column | Meaning |
|---|---|
| `date_key` | Snapshot date (→ `dim_date`) |
| `category_key` | Category (→ `dim_category`) |
| `sort_order` | Ranking used, e.g. `num_orders` = weekly best-sellers |
| `product_id` | Fahasa product id (→ `dim_product`) |
| `rank` | Rank among products in the category's best-seller list (1 = top) |
| `position` | Raw spot on Fahasa's page. Fahasa mixes links to book series into the list; they are skipped, so `position` has gaps and `rank` does not |
| `prev_rank`, `prev_date` | Rank on the previous day the product was listed in this category |
| `rank_change` | `prev_rank − rank`; positive means it moved up |
| `price` | Selling price shown |
| `original_price` | Crossed-out list price (empty when not on promotion) |
| `discount_pct` | Discount shown on the page (0 when none) |
| `on_promotion` | Price is below the original price |
| `rating_avg` | Average rating shown on the card (empty when no reviews) |
| `in_stock` | False when the card shows a stock label |
| `stock_label` | The label shown, e.g. *Sắp Có Hàng* (coming soon), *Hết hàng* (sold out) |
| `stock_status` | `in_stock`, `pre_order` (*Sắp Có Hàng*), `out_of_stock` (*Hết hàng*) or `other` for a new label |
| `is_trending` | Card shows Fahasa's trending icon |

**`fact_product_daily`**: one row per product per day its product page was read.

| Column | Meaning |
|---|---|
| `date_key`, `product_id` | Day and product |
| `price`, `original_price`, `discount_pct` | Prices on the product page |
| `availability`, `in_stock` | schema.org availability, e.g. `InStock`, `PreOrder`, `OutOfStock` |
| `stock_status` | The same categories as above, taken from `availability` |
| `rating_value`, `review_count` | Average rating (from the page's star bar, 100% = 5) and number of reviews, as shown on the page |
| `sold_qty` | The "Đã bán" (units sold) counter, e.g. "16.4k" → 16 400 |
| `sold_step` | Rounding of that counter: 100 for "16.4k", 1 000 for "3k", 1 for "856" |
| `prev_date`, `days_since_prev` | Previous reading of this product |
| `sold_delta`, `reviews_delta` | Change since the previous reading |
| `est_units_per_day` | `sold_delta / days_since_prev`; empty if the counter went down |

**`dim_product`**: one row per product ever listed: `title`, `url`, `sku` (barcode), `author`,
`translator`, `publisher`, `supplier`, `publish_year`, `pages`, `weight_g`, `cover_type`,
`language`, `category_path` (e.g. *Sách tiếng Việt > Văn học > Tiểu thuyết*), `category_leaf`,
`first_seen`, `last_seen`, `days_listed`, `has_details`.

**`dim_category`**: `category_key`, `category_name`, `category_url`.

**`dim_date`**: `date_key`, `year`, `month`, `day`, `year_month`, `iso_week`, `iso_weekday`
(1 = Monday), `weekday_name`, `is_weekend`.

### Staging and operations

| Table | Grain | Purpose |
|---|---|---|
| `stg_listing` | product × category page × day | Parsed category pages, as collected |
| `stg_product` | product × day | Parsed product pages, plus every spec-table field in `attributes_json` |
| `raw_pages` | archived page | Where each saved page came from (for `reparse`), with its card counts |
| `ref_category` | category | Categories from `config.toml` |
| `etl_runs` | run | Status, requests, rows loaded, page errors, quality results, duration |
| `dq_results` | check × run | Outcome of every quality check |
| `cloud_sync` | Databricks target × day | Which run of each day was last sent to Databricks |

## Data quality checks

| Check | Severity | Catches |
|---|---|---|
| `category_page_without_rows` | error | A category page was fetched but nothing was parsed (layout change) |
| `listing_volume_drop` | error | Today's rows are under half the median of the previous 7 days |
| `missing_identity` | error | Listing without an id, title or link |
| `missing_price` | error | Price missing or not positive |
| `price_above_original` | error | Selling price above the crossed-out price |
| `discount_out_of_range` | error | Discount below 0% or above 90% |
| `repeated_category_page` | error | Half or more of a page was already on an earlier page (page 2 repeated page 1) |
| `duplicate_listing` | warning | Same product twice in one category; the warehouse keeps its best position |
| `duplicate_position` | error | Two products in the same list position |
| `discount_mismatch` | warning | Shown discount differs from the computed one by over 2 points |
| `unknown_cards` | warning | A category page had cards in a layout the parser doesn't know (skipped) |
| `short_category_page` | warning | A page before the last had fewer than 48 cards |
| `product_page_not_parsed` | warning | A product page was fetched but not loaded |
| `product_missing_publisher` | warning | Product page without a publisher |
| `product_price_differs_from_listing` | warning | Product page and category page disagree (often a flash sale) |
| `sold_counter_missing` | warning | Over 20% of product pages had no units-sold counter (layout change) |
| `sold_counter_decreased` | warning | Units-sold counter fell by more than its rounding |

## Responsible collection

- Reads only public category and product pages, and checks robots.txt before every request.
  Never logs in, and never touches carts, accounts or search.
- One request at a time, 3–6 seconds apart, at most 300 per run, once a day.
  Stops early if the site returns errors.
- Identifies itself in its User-Agent as a personal portfolio project.
- Stores no personal data. Customer reviews and reviewer names are not parsed or saved.
- Raw pages never leave this computer (`data/` is git-ignored). `databricks-sync` sends parsed
  rows only, to your own workspace: keep those tables private. Publish analysis, charts and
  aggregated figures, not the scraped data.
- If Fahasa asks for collection to stop, or its terms forbid it, stop.

## Known limitations

- **Units sold is a rounded, cumulative counter.** Daily sales are estimated from day-to-day
  changes, so they are reliable only for products that sell more than the rounding step
  (100 units for "16.4k"). It may also count all-time sales across editions.
- **Ranks come from Fahasa's own sort**, whose exact formula is not public.
- **Review counts come from the visible page, not the structured data.** For books with no
  reviews, Fahasa's structured data (JSON-LD) shows a placeholder of 145 reviews and 5 stars,
  while the page shows 0. The parser reads the visible count and falls back to the structured
  data only when the page has no rating block.
- **Discount effects are correlations.** Promotions, new releases and social media buzz
  happen at the same time, so this data cannot prove a discount caused a rank change.
- **Coverage**: 6 categories, top 96 per category. Products outside the top 96 are not seen.
- **Pages overlap slightly.** Fahasa often repeats a few books from the bottom of page 1 at the top
  of page 2, so a category has fewer than 96 distinct products and a few near rank 48 may be missed.
- **Page layout changes** break parsing. The quality checks flag this the same day, and
  `reparse` re-applies a fixed parser to the saved pages.

## Project structure

```
fahasa_tracker/   config.py, fetch.py, parse.py, db.py, quality.py, pipeline.py, databricks_sync.py, cli.py
sql/              schema.sql (staging and operations), warehouse.sql and databricks_gold.sql (star schema)
tests/            parser, fetcher, quality, Databricks and end-to-end tests on synthetic pages
docs/             screenshots used in this README
databricks/       pipeline.sql (silver and gold tables), analysis.sql (business questions)
scripts/          run_daily.ps1, register_task.ps1
config.toml       categories, politeness limits, storage paths
data/             (git-ignored) fahasa.duckdb, raw/, export/
logs/             (git-ignored) one log file per day
```

## Next steps

- Move the warehouse SQL into **dbt** models with tests (`dbt-duckdb`).
- **Power BI** report on the Parquet export: rank movement, pricing and promotions, pre-orders,
  publisher share.
- Write up the analysis: findings, KPI definitions and recommendations.
