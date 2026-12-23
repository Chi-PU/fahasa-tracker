"""Databricks sync against a stand-in workspace.

The stand-in translates each Databricks SQL statement to DuckDB (with sqlglot) and runs it, so the
whole sync can be tested without an account. It checks our logic and SQL, not Databricks itself.
"""
import re
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from fahasa_tracker import db, pipeline
from fahasa_tracker import databricks_sync as ds
from fahasa_tracker.config import PROJECT_ROOT

from .conftest import make_config
from .test_pipeline import DAY1, DAY2, run, site

databricks_sql = pytest.importorskip("databricks.sdk.service.sql")
State = databricks_sql.StatementState


class FakeWorkspace:
    """Implements the few SDK calls the sync uses."""

    def __init__(self, root):
        self.root = root
        self.con = duckdb.connect()
        self.statements = []
        self.fail_on = None
        self.warehouses = SimpleNamespace(list=lambda: [SimpleNamespace(id="wh1")])
        self.files = SimpleNamespace(create_directory=self._mkdir, upload=self._upload)
        self.statement_execution = SimpleNamespace(execute_statement=self._execute)

    def _local(self, remote):
        assert remote.startswith("/Volumes/workspace/fahasa/landing/")
        return self.root / remote.lstrip("/")

    def _mkdir(self, path):
        self._local(path + "/").mkdir(parents=True, exist_ok=True)

    def _upload(self, path, contents, overwrite=False):
        assert overwrite
        self._local(path).write_bytes(contents.read())

    def _execute(self, statement, warehouse_id, **_):
        self.statements.append(statement)
        # Real Databricks reads "OVER w - x" as a window called "w-x" and rejects it.
        assert not re.search(r"OVER\s+\w+\s*-", statement), "put brackets around the window function"
        if self.fail_on and self.fail_on in statement:
            error = SimpleNamespace(message="simulated failure")
            return SimpleNamespace(status=SimpleNamespace(state=State.FAILED, error=error), result=None)
        rows = self._run(statement)
        return SimpleNamespace(status=SimpleNamespace(state=State.SUCCEEDED, error=None),
                               result=SimpleNamespace(data_array=rows))

    def _run(self, statement):
        if re.match(r"CREATE (SCHEMA|VOLUME)", statement):
            return []
        statement = re.sub(r"read_files\('([^']+)', format => 'parquet'\)",
                           lambda m: f"read_parquet('{self._local(m.group(1)).as_posix()}')", statement)
        # Databricks counts weekday() from Monday = 0, DuckDB from Sunday = 0.
        statement = re.sub(r"weekday\((\w+)\)", r"(isodow(\1) - 1)", statement)
        m = re.match(r"INSERT INTO (\w+) REPLACE WHERE (.+?) (SELECT .+)$", statement, re.S)
        parts = [f"DELETE FROM {m[1]} WHERE {m[2]}", f"INSERT INTO {m[1]} {m[3]}"] if m else [statement]
        rows = []
        for part in parts:
            part = re.sub(r"(CREATE OR REPLACE TABLE \w+)\s+COMMENT '[^']*'", r"\1", part)
            rows = self.con.execute(sqlglot.transpile(part, read="databricks", write="duckdb")[0]).fetchall()
        return [[None if v is None else str(v) for v in r] for r in rows]


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path, detail_top_n=3)


@pytest.fixture
def workspace(tmp_path):
    ws = FakeWorkspace(tmp_path / "cloud")
    yield ws
    ws.con.close()


def rows(con, table):
    cur = con.execute(f"SELECT * FROM {table} ORDER BY ALL")
    return [c[0] for c in cur.description], cur.fetchall()


def test_gold_tables_match_the_local_warehouse(cfg, workspace):
    run(cfg, DAY1, site(cfg, 1))
    run(cfg, DAY2, site(cfg, 2))
    assert ds.sync(cfg, client=workspace) == 2

    con = db.connect(cfg.db_path)
    try:
        for table in db.WAREHOUSE_TABLES:
            local, remote = rows(con, table), rows(workspace.con, table)
            assert remote[0] == local[0], f"{table}: different columns"
            assert remote[1] == local[1], f"{table}: different rows"
            assert local[1], f"{table} is empty, so the comparison proves nothing"
    finally:
        con.close()


def test_pipeline_and_analysis_sql_run(cfg, workspace):
    """databricks/*.sql is pasted into Databricks by hand, so make sure it matches our tables."""
    run(cfg, DAY1, site(cfg, 1))
    run(cfg, DAY2, site(cfg, 2))
    ds.sync(cfg, client=workspace)
    folder = PROJECT_ROOT / "databricks"
    for st in ds.split_statements((folder / "pipeline.sql").read_text(encoding="utf-8")):
        name = re.search(r"MATERIALIZED VIEW (\w+)", st)[1]
        workspace._run(f"CREATE OR REPLACE TABLE {name} AS\n" + re.split(r"\nAS\n", st, maxsplit=1)[1])
    for question in ds.split_statements((folder / "analysis.sql").read_text(encoding="utf-8")):
        assert workspace._run(question.replace("workspace.fahasa.", ""))
    book = workspace.con.execute("""SELECT rank, sold_qty, est_sold_per_day FROM gold_book_sales
                                    WHERE product_id = 11""").fetchall()
    assert book == [(1, 1900, 700.0)]
    stock = workspace.con.execute("""SELECT category_key, pct_pre_order, pct_out_of_stock FROM gold_category_daily
                                     WHERE snapshot_date = ? ORDER BY 1""", [DAY2]).fetchall()
    assert stock == [("thieu-nhi", 0.0, 0.0), ("van-hoc", 25.0, 25.0)]


def test_only_new_or_changed_days_are_sent(cfg, workspace):
    run(cfg, DAY1, site(cfg, 1))
    assert ds.sync(cfg, client=workspace) == 1
    assert ds.sync(cfg, client=workspace) == 0
    run(cfg, DAY2, site(cfg, 2))
    assert ds.sync(cfg, client=workspace) == 1
    pipeline.reparse(cfg, DAY1)
    assert ds.sync(cfg, client=workspace) == 1
    assert ds.sync(cfg, client=workspace, resend_all=True) == 2
    # sent several times, stored once
    assert workspace.con.execute("SELECT count(*) FROM bronze_listing").fetchone()[0] == 10


def test_day_with_quality_errors_is_held_back(cfg, workspace):
    pages = site(cfg)
    vh = cfg.categories[0]
    pages[cfg.category_url(vh, 2)] = pages[cfg.category_url(vh, 1)]
    run(cfg, DAY1, pages)
    assert ds.sync(cfg, client=workspace) == 0
    assert workspace.statements == []


def test_failed_sync_is_retried_next_time(cfg, workspace):
    run(cfg, DAY1, site(cfg, 1))
    workspace.fail_on = "TABLE fact_product_daily"
    with pytest.raises(ds.SyncError, match="simulated failure"):
        ds.sync(cfg, client=workspace)
    workspace.fail_on = None
    assert ds.sync(cfg, client=workspace) == 1


def test_row_count_mismatch_stops_the_sync(cfg, workspace, monkeypatch):
    run(cfg, DAY1, site(cfg, 1))
    monkeypatch.setattr(ds.Databricks, "count", lambda self, *a: 1)
    with pytest.raises(ds.SyncError, match="expected 5"):
        ds.sync(cfg, client=workspace)


def test_dry_run_does_not_connect(cfg):
    run(cfg, DAY1, site(cfg, 1))
    assert ds.sync(cfg, dry_run=True) == 1  # no client given: connecting would fail


def test_missing_login_gives_instructions(cfg, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "none.cfg"))
    for name in ("DATABRICKS_HOST", "DATABRICKS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    run(cfg, DAY1, site(cfg, 1))
    with pytest.raises(ds.SyncError, match="databricks auth login"):
        ds.sync(cfg)


def test_waits_for_a_starting_warehouse(cfg):
    def reply(state, data=None):
        return SimpleNamespace(statement_id="s1", status=SimpleNamespace(state=state, error=None),
                               result=SimpleNamespace(data_array=data))
    replies = [reply(State.RUNNING), reply(State.SUCCEEDED, [["7"]])]
    client = SimpleNamespace(statement_execution=SimpleNamespace(
        execute_statement=lambda **_: reply(State.PENDING), get_statement=lambda _: replies.pop(0)))
    naps = []
    dbx = ds.Databricks(replace(cfg.databricks, warehouse_id="wh"), client=client, sleep=naps.append)
    assert dbx.count("t", "d", [date(2026, 12, 20)]) == 7
    assert naps == [5, 5]


def test_unsafe_names_are_rejected(cfg):
    with pytest.raises(ds.SyncError, match="schema"):
        ds.Databricks(replace(cfg.databricks, schema="x; DROP TABLE y"), client=object())
