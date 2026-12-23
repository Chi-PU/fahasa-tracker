"""The daily run: extract -> archive -> parse -> load -> build warehouse -> quality checks."""
from __future__ import annotations

import gzip
import logging
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import db, quality
from .config import Config
from .fetch import BudgetExhausted, FetchError, PoliteFetcher, TooManyErrors
from .parse import ParseError, parse_category_page, parse_product_page

log = logging.getLogger(__name__)

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL = 0, 1, 2


@dataclass
class RunStats:
    listing_rows: int = 0
    detail_rows: int = 0
    page_errors: int = 0
    notes: list[str] = field(default_factory=list)


def _raw_rel(snapshot_date: date, kind: str, name: str) -> str:
    return f"{snapshot_date.isoformat()}/{kind}/{name}.html.gz"


def run_daily(cfg: Config, snapshot_date: date | None = None, *, fetcher: PoliteFetcher | None = None,
              category_keys: list[str] | None = None) -> int:
    snapshot_date = snapshot_date or date.today()
    categories = [c for c in cfg.categories if not category_keys or c.key in category_keys]
    if category_keys and len(categories) != len(set(category_keys)):
        unknown = set(category_keys) - {c.key for c in categories}
        raise SystemExit(f"Unknown category key(s): {', '.join(sorted(unknown))}")

    con = db.connect(cfg.db_path)
    db.sync_categories(con, cfg.categories, cfg.base_url)
    run_id = db.start_run(con, snapshot_date)
    stats = RunStats()
    status = "success"
    log.info("Run %s for %s: %d categories", run_id, snapshot_date, len(categories))

    try:
        fetcher = fetcher or PoliteFetcher(cfg)
        _collect_categories(cfg, con, fetcher, snapshot_date, categories, run_id, stats)
        _collect_details(cfg, con, fetcher, snapshot_date, run_id, stats)
    except BudgetExhausted as e:
        status = "partial"
        stats.notes.append(str(e))
        log.warning("%s; the rest waits for the next run", e)
    except (TooManyErrors, FetchError) as e:
        status = "failed" if stats.listing_rows == 0 else "partial"
        stats.notes.append(str(e))
        log.error("%s", e)
    except Exception as e:  # keep the run log honest even on a bug
        status = "failed"
        stats.notes.append(f"{type(e).__name__}: {e}")
        log.exception("Run failed")

    requests_made = fetcher.requests_made if fetcher else 0
    from_cache = fetcher.pages_from_cache if fetcher else 0
    db.build_warehouse(con)
    results = quality.run_checks(con, snapshot_date, run_id)
    errors, warnings = quality.summarize(results)
    _log_quality(results)
    if stats.page_errors and status == "success":
        status = "partial"
    if errors and status == "success":
        status = "partial"
        stats.notes.append(f"{errors} data quality check(s) failed")

    db.finish_run(
        con, run_id, status=status, requests_made=requests_made, pages_from_cache=from_cache,
        listing_rows=stats.listing_rows, detail_rows=stats.detail_rows,
        page_errors=stats.page_errors, dq_errors=errors, dq_warnings=warnings,
        message="; ".join(stats.notes) or None,
    )
    con.close()
    _prune_raw(cfg, snapshot_date)
    log.info(
        "Run %s %s: %d listing rows, %d product pages, %d requests (%d pages from archive), "
        "%d page errors, %d quality errors, %d warnings",
        run_id, status.upper(), stats.listing_rows, stats.detail_rows, requests_made, from_cache,
        stats.page_errors, errors, warnings,
    )
    return {"success": EXIT_OK, "partial": EXIT_PARTIAL}.get(status, EXIT_FAILED)


def _collect_categories(cfg, con, fetcher, snapshot_date, categories, run_id, stats) -> None:
    for cat in categories:
        for page_no in range(1, cfg.pages_per_category + 1):
            url = cfg.category_url(cat, page_no)
            rel = _raw_rel(snapshot_date, "category", f"{cat.key}__{cfg.sort}__{cfg.page_size}__p{page_no}")
            try:
                page = fetcher.get(url, cfg.raw_dir / rel)
            except FetchError as e:
                stats.page_errors += 1
                log.error("Category %s page %d: %s", cat.key, page_no, e)
                break
            try:
                parsed = parse_category_page(page.html, page_no, cfg.page_size)
            except ParseError as e:
                parsed = None
                stats.page_errors += 1
                log.error("Category %s page %d could not be parsed: %s", cat.key, page_no, e)
            db.record_raw_page(con, snapshot_date, rel, "category", url, run_id=run_id,
                               from_cache=page.from_cache, category_key=cat.key, sort_order=cfg.sort,
                               page_no=page_no, page_size=cfg.page_size,
                               card_count=parsed.card_count if parsed else None,
                               unknown_cards=parsed.unknown_cards if parsed else None)
            if parsed is None:
                break
            stats.listing_rows += db.load_listings(con, snapshot_date, cat.key, cfg.sort, page_no,
                                                   parsed.listings, run_id)
            log.info("Category %-15s page %d: %2d products, %d series links skipped%s%s",
                     cat.key, page_no, len(parsed.listings), parsed.series_cards,
                     f", {parsed.unknown_cards} unknown cards skipped" if parsed.unknown_cards else "",
                     " (archive)" if page.from_cache else "")
            if parsed.card_count < cfg.page_size:
                break  # last page of this category


def _collect_details(cfg, con, fetcher, snapshot_date, run_id, stats) -> None:
    targets = db.detail_targets(con, snapshot_date, cfg.detail_top_n, cfg.detail_refresh_days,
                                cfg.max_other_products)
    log.info("Reading %d product pages", len(targets))
    for product_id, url in targets:
        if not url.startswith(cfg.base_url + "/"):
            log.warning("Skipping product %s with an unexpected link: %s", product_id, url)
            continue
        rel = _raw_rel(snapshot_date, "product", str(product_id))
        try:
            page = fetcher.get(url, cfg.raw_dir / rel)
        except FetchError as e:
            stats.page_errors += 1
            log.error("Product %s: %s", product_id, e)
            continue
        db.record_raw_page(con, snapshot_date, rel, "product", url, run_id=run_id,
                           from_cache=page.from_cache, product_id=product_id)
        try:
            detail = parse_product_page(page.html, url)
        except ParseError as e:
            stats.page_errors += 1
            log.error("Product %s could not be parsed: %s", product_id, e)
            continue
        if detail.product_id != product_id:
            log.warning("Product page %s reports id %s; keeping the listing id", url, detail.product_id)
            detail.product_id = product_id
        db.load_product(con, snapshot_date, detail, run_id)
        stats.detail_rows += 1


def reparse(cfg: Config, snapshot_date: date) -> int:
    """Rebuild one day's staging rows from the archived pages, without any network access."""
    con = db.connect(cfg.db_path)
    pages = con.execute(
        """SELECT raw_path, kind, url, category_key, sort_order, page_no, page_size, product_id
           FROM raw_pages WHERE snapshot_date = ? ORDER BY kind, category_key, page_no, product_id""",
        [snapshot_date],
    ).fetchall()
    if not pages:
        log.error("No archived pages recorded for %s", snapshot_date)
        return EXIT_FAILED

    con.execute("DELETE FROM stg_listing WHERE snapshot_date = ?", [snapshot_date])
    con.execute("DELETE FROM stg_product WHERE snapshot_date = ?", [snapshot_date])
    run_id = db.start_run(con, snapshot_date)
    stats = RunStats()
    for raw_path, kind, url, cat, sort, page_no, page_size, product_id in pages:
        path = cfg.raw_dir / raw_path
        if not path.exists():
            stats.page_errors += 1
            log.error("Archived page missing (pruned?): %s", raw_path)
            continue
        html = gzip.decompress(path.read_bytes()).decode("utf-8")
        try:
            if kind == "category":
                parsed = parse_category_page(html, page_no, page_size)
                stats.listing_rows += db.load_listings(
                    con, snapshot_date, cat, sort, page_no, parsed.listings, run_id)
                con.execute(
                    "UPDATE raw_pages SET card_count = ?, unknown_cards = ? WHERE snapshot_date = ? AND raw_path = ?",
                    [parsed.card_count, parsed.unknown_cards, snapshot_date, raw_path])
            else:
                detail = parse_product_page(html, url)
                detail.product_id = product_id
                db.load_product(con, snapshot_date, detail, run_id)
                stats.detail_rows += 1
        except ParseError as e:
            stats.page_errors += 1
            log.error("%s could not be parsed: %s", raw_path, e)
    db.build_warehouse(con)
    results = quality.run_checks(con, snapshot_date, run_id)
    errors, warnings = quality.summarize(results)
    _log_quality(results)
    status = "success" if not (errors or stats.page_errors) else "partial"
    db.finish_run(con, run_id, status=status, requests_made=0, pages_from_cache=len(pages),
                  listing_rows=stats.listing_rows, detail_rows=stats.detail_rows,
                  page_errors=stats.page_errors, dq_errors=errors, dq_warnings=warnings,
                  message="reparse from archive")
    con.close()
    log.info("Reparsed %s: %d listing rows, %d product rows", snapshot_date, stats.listing_rows,
             stats.detail_rows)
    return EXIT_OK if status == "success" else EXIT_PARTIAL


def _log_quality(results) -> None:
    for r in results:
        if r.passed:
            continue
        level = logging.ERROR if r.check.severity == "error" else logging.WARNING
        log.log(level, "Quality %s %s: %d row(s), e.g. %s", r.check.severity, r.check.name,
                r.failed_rows, "; ".join(r.sample))


def _prune_raw(cfg: Config, today: date) -> None:
    if cfg.raw_retention_days <= 0 or not cfg.raw_dir.exists():
        return
    cutoff = today - timedelta(days=cfg.raw_retention_days)
    for folder in cfg.raw_dir.iterdir():
        try:
            day = date.fromisoformat(folder.name)
        except ValueError:
            continue
        if folder.is_dir() and day < cutoff:
            shutil.rmtree(folder)
            log.info("Deleted archived pages from %s (older than %d days)", day, cfg.raw_retention_days)
