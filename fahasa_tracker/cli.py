"""Command line: python -m fahasa_tracker <command>"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from . import databricks_sync, db, pipeline, quality
from .config import load_config


log = logging.getLogger(__name__)


def _setup_logging(log_dir, verbose: bool) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    file_handler = logging.FileHandler(log_dir / f"{date.today().isoformat()}.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    for stream in (sys.stdout, sys.stderr):  # Vietnamese text on a Windows console
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if sys.stderr is not None:  # pythonw.exe (used by Task Scheduler) has no console
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _date(s: str) -> date:
    return date.fromisoformat(s)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fahasa_tracker", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="collect today's snapshot (the daily job)")
    run.add_argument("--categories", nargs="+", metavar="KEY", help="only these category keys")
    run.add_argument("--pages", type=int, help="pages per category")
    run.add_argument("--detail-top-n", type=int, help="product pages re-read per category")
    run.add_argument("--max-other-products", type=int, help="product pages to read outside the top N")
    run.add_argument("--max-requests", type=int, help="request cap for this run")

    rp = sub.add_parser("reparse", help="rebuild a day's tables from archived pages (no network)")
    rp.add_argument("--date", type=_date, required=True, help="YYYY-MM-DD")

    ck = sub.add_parser("check", help="re-run the data quality checks for a day")
    ck.add_argument("--date", type=_date, help="YYYY-MM-DD (default: latest snapshot)")

    sub.add_parser("build", help="rebuild the warehouse tables from staging")

    ex = sub.add_parser("export", help="write warehouse tables to files for Power BI or Excel")
    ex.add_argument("--format", choices=["parquet", "csv"], default="parquet")

    dbx = sub.add_parser("databricks-sync", help="send new days to Databricks and rebuild its tables")
    dbx.add_argument("--dry-run", action="store_true", help="only list the days that would be sent")
    dbx.add_argument("--all", action="store_true", help="send every day again")

    sub.add_parser("status", help="show recent runs and table sizes")

    args = parser.parse_args(argv)
    cfg = load_config()
    _setup_logging(cfg.log_dir, args.verbose)

    if args.command == "run":
        cfg = cfg.with_overrides(
            pages_per_category=args.pages, detail_top_n=args.detail_top_n,
            max_other_products=args.max_other_products, max_requests=args.max_requests,
        )
        code = pipeline.run_daily(cfg, category_keys=args.categories)
        if cfg.databricks.sync_after_run and code != pipeline.EXIT_FAILED:
            # The collected data is safe locally, so a sync problem makes the run partial, not failed.
            code = max(code, _sync(cfg, on_error=pipeline.EXIT_PARTIAL))
        return code
    if args.command == "databricks-sync":
        return _sync(cfg, dry_run=args.dry_run, resend_all=args.all)
    if args.command == "reparse":
        return pipeline.reparse(cfg, args.date)

    con = db.connect(cfg.db_path)
    try:
        if args.command == "build":
            db.build_warehouse(con)
            print("Warehouse tables rebuilt.")
        elif args.command == "export":
            db.build_warehouse(con)
            for path in db.export_tables(con, cfg.export_dir, args.format):
                print(f"wrote {path}")
        elif args.command == "check":
            day = args.date or con.execute("SELECT max(snapshot_date) FROM stg_listing").fetchone()[0]
            if day is None:
                print("No snapshots yet.")
                return 1
            results = quality.run_checks(con, day, None)
            for r in results:
                mark = "ok  " if r.passed else ("FAIL" if r.check.severity == "error" else "warn")
                extra = f"  {r.failed_rows} row(s), e.g. {'; '.join(r.sample)}" if not r.passed else ""
                print(f"[{mark}] {r.check.name}{extra}")
            errors, _ = quality.summarize(results)
            return 1 if errors else 0
        elif args.command == "status":
            _print_status(con)
    finally:
        con.close()
    return 0


def _sync(cfg, on_error: int = pipeline.EXIT_FAILED, **options) -> int:
    logging.getLogger("databricks").setLevel(logging.WARNING)
    try:
        databricks_sync.sync(cfg, **options)
        return pipeline.EXIT_OK
    except databricks_sync.SyncError as e:
        log.error("Databricks sync stopped: %s", e)
    except Exception:  # network and permission errors raised by the Databricks library
        log.exception("Databricks sync failed; the same days will be sent next time")
    return on_error


def _print_status(con) -> None:
    runs = con.execute(
        """SELECT run_id, snapshot_date, status, requests_made, listing_rows, detail_rows,
                  page_errors, dq_errors, dq_warnings,
                  round(date_diff('second', started_at, finished_at) / 60.0, 1)
           FROM etl_runs ORDER BY run_id DESC LIMIT 7"""
    ).fetchall()
    print("Recent runs")
    print(f"{'run':>4} {'date':10} {'status':8} {'req':>4} {'listings':>8} {'products':>8} "
          f"{'pgErr':>5} {'dqErr':>5} {'dqWarn':>6} {'min':>5}")
    for r in runs:
        print(f"{r[0]:>4} {str(r[1]):10} {r[2]:8} {r[3] or 0:>4} {r[4] or 0:>8} {r[5] or 0:>8} "
              f"{r[6] or 0:>5} {r[7] or 0:>5} {r[8] or 0:>6} {r[9] if r[9] is not None else '':>5}")
    print("\nTable rows")
    for table in ("stg_listing", "stg_product", *db.WAREHOUSE_TABLES):
        try:
            n = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        except Exception:
            n = "(not built yet)"
        print(f"  {table:20} {n}")
