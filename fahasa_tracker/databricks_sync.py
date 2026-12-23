"""Send the collected data to Databricks: local staging -> volume -> bronze -> gold tables.

Collection stays on this computer because Databricks Free Edition restricts outbound internet
access. Only parsed rows are uploaded, never the archived web pages.

Login is handled by the Databricks CLI (`databricks auth login`), so no password or token is
ever stored in this project.
"""
from __future__ import annotations

import logging
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import db
from .config import Config, DatabricksSettings

log = logging.getLogger(__name__)

# local staging table -> (volume folder, bronze table)
DAILY_TABLES = {
    "stg_listing": ("listing", "bronze_listing"),
    "stg_product": ("product", "bronze_product"),
}
GOLD_FACTS = ("fact_daily_listing", "fact_product_daily")
TYPE_MAP = {
    "DATE": "DATE", "VARCHAR": "STRING", "INTEGER": "INT", "BIGINT": "BIGINT",
    "DOUBLE": "DOUBLE", "BOOLEAN": "BOOLEAN", "TIMESTAMP": "TIMESTAMP",
}
STATEMENT_TIMEOUT_SECONDS = 600


class SyncError(Exception):
    """The sync could not be completed; the message says what to do."""


@dataclass(frozen=True)
class PendingDay:
    snapshot_date: date
    run_id: int
    dq_errors: int


def target_name(s: DatabricksSettings) -> str:
    return f"{s.profile}:{s.catalog}.{s.schema}"


def pending_days(con, target: str, include_synced: bool = False) -> list[PendingDay]:
    """Days collected or re-parsed since they were last sent to this target."""
    rows = con.execute(
        """
        WITH latest AS (
            SELECT snapshot_date, run_id, coalesce(dq_errors, 0) AS dq_errors
            FROM etl_runs
            WHERE finished_at IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY snapshot_date ORDER BY run_id DESC) = 1
        )
        SELECT l.snapshot_date, l.run_id, l.dq_errors
        FROM latest l
        LEFT JOIN cloud_sync c ON c.snapshot_date = l.snapshot_date AND c.target = ?
        WHERE l.snapshot_date IN (SELECT snapshot_date FROM stg_listing)
          AND (? OR c.run_id IS NULL OR c.run_id < l.run_id)
        ORDER BY l.snapshot_date
        """,
        [target, include_synced],
    ).fetchall()
    return [PendingDay(*r) for r in rows]


def split_statements(sql: str) -> list[str]:
    """The Databricks SQL API runs one statement per call."""
    without_comments = "\n".join(x for x in sql.splitlines() if not x.lstrip().startswith("--"))
    return [s.strip() for s in without_comments.split(";") if s.strip()]


class Databricks:
    """A thin wrapper over the Databricks SDK: run SQL and upload files."""

    def __init__(self, settings: DatabricksSettings, client=None, sleep=time.sleep):
        for label in ("catalog", "schema", "volume"):
            if not re.fullmatch(r"[A-Za-z0-9_]+", getattr(settings, label)):
                raise SyncError(f"[databricks] {label} may only use letters, digits and underscores")
        self.settings = settings
        self._sleep = sleep
        self.client = client or self._connect(settings)
        self.warehouse_id = settings.warehouse_id or self._first_warehouse()

    @staticmethod
    def _connect(settings: DatabricksSettings):
        try:
            from databricks.sdk import WorkspaceClient
        except ImportError as e:
            raise SyncError("The Databricks library is missing or broken. Run: "
                            f"pip install -r requirements.txt ({e})") from e
        try:
            return WorkspaceClient(profile=settings.profile)
        except ValueError as e:
            raise SyncError(
                f"Not logged in to Databricks (profile '{settings.profile}'). Run: databricks auth login "
                f"--host https://<your-workspace>.cloud.databricks.com --profile {settings.profile}"
            ) from e

    def _first_warehouse(self) -> str:
        warehouse = next(iter(self.client.warehouses.list()), None)
        if warehouse is None:
            raise SyncError("No SQL warehouse found in the workspace. Open SQL Warehouses in Databricks "
                            "and create one.")
        return warehouse.id

    @property
    def volume_path(self) -> str:
        s = self.settings
        return f"/Volumes/{s.catalog}/{s.schema}/{s.volume}"

    def sql(self, statement: str, *, in_schema: bool = True) -> list[list]:
        from databricks.sdk.service.sql import ExecuteStatementRequestOnWaitTimeout, StatementState

        where = {"catalog": self.settings.catalog, "schema": self.settings.schema} if in_schema else {}
        response = self.client.statement_execution.execute_statement(
            statement=statement, warehouse_id=self.warehouse_id, wait_timeout="50s",
            on_wait_timeout=ExecuteStatementRequestOnWaitTimeout.CONTINUE, **where,
        )
        waited = 0
        while response.status.state in (StatementState.PENDING, StatementState.RUNNING):
            if waited >= STATEMENT_TIMEOUT_SECONDS:
                self.client.statement_execution.cancel_execution(response.statement_id)
                raise SyncError(f"Databricks took over {STATEMENT_TIMEOUT_SECONDS // 60} minutes on one step")
            self._sleep(5)
            waited += 5
            response = self.client.statement_execution.get_statement(response.statement_id)
        if response.status.state != StatementState.SUCCEEDED:
            detail = response.status.error.message if response.status.error else response.status.state
            raise SyncError(f"Databricks rejected a statement: {detail}\n{statement[:300]}")
        return (response.result.data_array or []) if response.result else []

    def count(self, table: str, column: str, days: list[date]) -> int:
        in_list = ", ".join(f"DATE'{d.isoformat()}'" for d in days)
        return int(self.sql(f"SELECT count(*) FROM {table} WHERE {column} IN ({in_list})")[0][0])

    def upload(self, local: Path, folder: str) -> str:
        directory = f"{self.volume_path}/{folder}"
        self.client.files.create_directory(directory)
        remote = f"{directory}/{local.name}"
        with open(local, "rb") as f:
            self.client.files.upload(remote, f, overwrite=True)
        return remote


def _columns(con, table: str) -> list[tuple[str, str]]:
    return [(r[0], TYPE_MAP[r[1]]) for r in con.execute(f"DESCRIBE {table}").fetchall()]


def _set_up(con, dbx: Databricks) -> None:
    s = dbx.settings
    dbx.sql(f"CREATE SCHEMA IF NOT EXISTS {s.catalog}.{s.schema}", in_schema=False)
    dbx.sql(f"CREATE VOLUME IF NOT EXISTS {s.catalog}.{s.schema}.{s.volume}", in_schema=False)
    for local_table, (_, bronze) in DAILY_TABLES.items():
        cols = ", ".join(f"{name} {kind}" for name, kind in _columns(con, local_table))
        dbx.sql(f"CREATE TABLE IF NOT EXISTS {bronze} ({cols})")


def _load_day(con, dbx: Databricks, day: date, tmp: Path) -> dict[str, int]:
    """Upload one day and replace it in bronze, so sending a day twice never duplicates rows."""
    counts = {}
    for local_table, (folder, bronze) in DAILY_TABLES.items():
        (tmp / folder).mkdir(exist_ok=True)
        path = tmp / folder / f"{day.isoformat()}.parquet"
        where = f"snapshot_date = DATE '{day.isoformat()}'"
        con.execute(f"COPY (SELECT * FROM {local_table} WHERE {where}) TO '{path.as_posix()}' (FORMAT PARQUET)")
        expected = con.execute(f"SELECT count(*) FROM {local_table} WHERE {where}").fetchone()[0]
        remote = dbx.upload(path, folder)
        select = ", ".join(f"CAST({name} AS {kind}) AS {name}" for name, kind in _columns(con, local_table))
        dbx.sql(
            f"INSERT INTO {bronze} REPLACE WHERE snapshot_date = DATE'{day.isoformat()}' "
            f"SELECT {select} FROM read_files('{remote}', format => 'parquet')"
        )
        loaded = dbx.count(bronze, "snapshot_date", [day])
        if loaded != expected:
            raise SyncError(f"{bronze} has {loaded} rows for {day}, expected {expected}")
        counts[local_table] = expected
    return counts


def _load_categories(con, dbx: Databricks, tmp: Path) -> None:
    path = tmp / "category.parquet"
    con.execute(f"COPY ref_category TO '{path.as_posix()}' (FORMAT PARQUET)")
    remote = dbx.upload(path, "category")
    dbx.sql(
        "CREATE OR REPLACE TABLE bronze_category AS "
        f"SELECT category_key, category_name, category_url FROM read_files('{remote}', format => 'parquet')"
    )


def sync(cfg: Config, *, resend_all: bool = False, dry_run: bool = False, client=None) -> int:
    """Send every pending day. Returns the number of days sent (or that would be, for dry_run)."""
    con = db.connect(cfg.db_path)
    try:
        target = target_name(cfg.databricks)
        ready = []
        for day in pending_days(con, target, include_synced=resend_all):
            if day.dq_errors:
                log.warning("Holding back %s: %d quality error(s). Fix them, then run reparse.",
                            day.snapshot_date, day.dq_errors)
            else:
                ready.append(day)
        if not ready:
            log.info("Databricks is up to date: nothing to send")
            return 0
        days = [d.snapshot_date for d in ready]
        if dry_run:
            log.info("Would send %d day(s) to %s: %s", len(days), target, ", ".join(map(str, days)))
            return len(days)

        dbx = Databricks(cfg.databricks, client=client)
        log.info("Connected to Databricks; preparing %s.%s", cfg.databricks.catalog, cfg.databricks.schema)
        _set_up(con, dbx)
        sent = {}
        with tempfile.TemporaryDirectory(prefix="fahasa_sync_") as folder:
            tmp = Path(folder)
            _load_categories(con, dbx, tmp)
            for day in days:
                sent[day] = _load_day(con, dbx, day, tmp)
                log.info("Loaded %s: %d listings, %d product pages", day, sent[day]["stg_listing"],
                         sent[day]["stg_product"])

        for statement in split_statements((db.SQL_DIR / "databricks_gold.sql").read_text(encoding="utf-8")):
            dbx.sql(statement)
        db.build_warehouse(con)
        for fact in GOLD_FACTS:
            marks = ", ".join("?" for _ in days)
            expected = con.execute(f"SELECT count(*) FROM {fact} WHERE date_key IN ({marks})", days).fetchone()[0]
            remote = dbx.count(fact, "date_key", days)
            if remote != expected:
                raise SyncError(f"{fact} has {remote} rows on Databricks, expected {expected}")

        # Recorded last: if any step above failed, the same days are sent again next time.
        for day in ready:
            con.execute(
                "INSERT OR REPLACE INTO cloud_sync VALUES (?, ?, ?, ?, ?, ?)",
                [target, day.snapshot_date, day.run_id, sent[day.snapshot_date]["stg_listing"],
                 sent[day.snapshot_date]["stg_product"], datetime.now()],
            )
        log.info("Databricks sync done: %d day(s) sent, row counts match", len(days))
        return len(days)
    finally:
        con.close()
