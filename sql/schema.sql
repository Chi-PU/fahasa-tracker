-- Operational and staging tables. Safe to run on every start (IF NOT EXISTS).
-- Warehouse tables (dim_*, fact_*) are rebuilt from staging by warehouse.sql.

CREATE SEQUENCE IF NOT EXISTS seq_run_id START 1;

-- One row per pipeline run.
CREATE TABLE IF NOT EXISTS etl_runs (
    run_id            INTEGER PRIMARY KEY,
    snapshot_date     DATE      NOT NULL,
    started_at        TIMESTAMP NOT NULL,
    finished_at       TIMESTAMP,
    status            VARCHAR   NOT NULL,   -- running | success | partial | failed
    requests_made     INTEGER,
    pages_from_cache  INTEGER,
    listing_rows      INTEGER,
    detail_rows       INTEGER,
    page_errors       INTEGER,
    dq_errors         INTEGER,
    dq_warnings       INTEGER,
    message           VARCHAR
);

-- Every archived page, so staging can be rebuilt from the raw layer (`reparse`).
CREATE TABLE IF NOT EXISTS raw_pages (
    snapshot_date  DATE      NOT NULL,
    raw_path       VARCHAR   NOT NULL,      -- relative to the raw folder
    kind           VARCHAR   NOT NULL,      -- category | product
    url            VARCHAR   NOT NULL,
    category_key   VARCHAR,
    sort_order     VARCHAR,
    page_no        INTEGER,
    page_size      INTEGER,
    product_id     BIGINT,
    card_count     INTEGER,                 -- category pages: cards on the page
    unknown_cards  INTEGER,                 -- category pages: cards the parser skipped
    from_cache     BOOLEAN,
    recorded_at    TIMESTAMP NOT NULL,
    run_id         INTEGER,
    PRIMARY KEY (snapshot_date, raw_path)
);

-- Categories from config.toml.
CREATE TABLE IF NOT EXISTS ref_category (
    category_key   VARCHAR PRIMARY KEY,
    category_name  VARCHAR NOT NULL,
    category_url   VARCHAR NOT NULL
);

-- One row per product per category page per day (no key on purpose:
-- duplicates are caught by the quality checks instead of crashing the load).
CREATE TABLE IF NOT EXISTS stg_listing (
    snapshot_date   DATE     NOT NULL,
    category_key    VARCHAR  NOT NULL,
    sort_order      VARCHAR  NOT NULL,
    page_no         INTEGER  NOT NULL,
    position        INTEGER  NOT NULL,   -- spot in Fahasa's list, series cards included
    product_id      BIGINT,
    title           VARCHAR,
    url             VARCHAR,
    price           BIGINT,
    original_price  BIGINT,
    discount_pct    DOUBLE,
    rating_avg      DOUBLE,
    stock_label     VARCHAR,
    in_stock        BOOLEAN,
    is_trending     BOOLEAN,
    run_id          INTEGER,
    loaded_at       TIMESTAMP NOT NULL
);

-- One row per product page per day.
CREATE TABLE IF NOT EXISTS stg_product (
    snapshot_date    DATE    NOT NULL,
    product_id       BIGINT  NOT NULL,
    url              VARCHAR,
    name             VARCHAR,
    sku              VARCHAR,
    author           VARCHAR,
    translator       VARCHAR,
    publisher        VARCHAR,
    supplier         VARCHAR,
    publish_year     INTEGER,
    pages            INTEGER,
    weight_g         INTEGER,
    cover_type       VARCHAR,
    package_size     VARCHAR,
    language         VARCHAR,
    category_path    VARCHAR,
    category_leaf    VARCHAR,
    price            BIGINT,
    original_price   BIGINT,
    availability     VARCHAR,
    in_stock         BOOLEAN,
    rating_value     DOUBLE,
    review_count     INTEGER,
    sold_text        VARCHAR,
    sold_qty         BIGINT,
    sold_step        INTEGER,
    attributes_json  VARCHAR,
    run_id           INTEGER,
    loaded_at        TIMESTAMP NOT NULL
);

-- Which version (run) of each day was last sent to a Databricks target.
CREATE TABLE IF NOT EXISTS cloud_sync (
    target         VARCHAR   NOT NULL,   -- profile:catalog.schema
    snapshot_date  DATE      NOT NULL,
    run_id         INTEGER   NOT NULL,
    listing_rows   INTEGER,
    product_rows   INTEGER,
    synced_at      TIMESTAMP NOT NULL,
    PRIMARY KEY (target, snapshot_date)
);

-- Results of every data quality check.
CREATE TABLE IF NOT EXISTS dq_results (
    run_id         INTEGER,
    snapshot_date  DATE      NOT NULL,
    check_name     VARCHAR   NOT NULL,
    severity       VARCHAR   NOT NULL,   -- error | warning
    failed_rows    INTEGER   NOT NULL,
    sample         VARCHAR,
    checked_at     TIMESTAMP NOT NULL
);
