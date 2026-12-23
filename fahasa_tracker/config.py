"""Load config.toml into a typed settings object."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Category:
    key: str
    name: str
    path: str


@dataclass(frozen=True)
class DatabricksSettings:
    profile: str = "fahasa"
    catalog: str = "workspace"
    schema: str = "fahasa"
    volume: str = "landing"
    warehouse_id: str = ""
    sync_after_run: bool = False


@dataclass(frozen=True)
class Config:
    base_url: str
    user_agent: str
    min_delay: float
    max_delay: float
    max_requests: int
    max_retries: int
    stop_after_errors: int
    timeout: float
    sort: str
    page_size: int
    pages_per_category: int
    detail_top_n: int
    detail_refresh_days: int
    max_other_products: int
    categories: tuple[Category, ...]
    db_path: Path
    raw_dir: Path
    export_dir: Path
    log_dir: Path
    raw_retention_days: int
    databricks: DatabricksSettings = DatabricksSettings()

    def with_overrides(self, **changes) -> "Config":
        """Return a copy with some settings replaced (None values are ignored)."""
        return replace(self, **{k: v for k, v in changes.items() if v is not None})

    def category_url(self, category: Category, page: int) -> str:
        return (
            f"{self.base_url}{category.path}"
            f"?order={self.sort}&limit={self.page_size}&p={page}"
        )


def load_config(path: Path | None = None) -> Config:
    path = path or PROJECT_ROOT / "config.toml"
    with open(path, "rb") as f:
        c = tomllib.load(f)

    site, polite, coll, store = c["site"], c["politeness"], c["collection"], c["storage"]
    if polite["min_delay_seconds"] < 1:
        raise ValueError("min_delay_seconds must be at least 1 second")
    if coll["detail_refresh_days"] < 1:
        raise ValueError("detail_refresh_days must be at least 1")
    if coll["page_size"] not in (12, 24, 48):
        raise ValueError("page_size must be 12, 24 or 48")

    def p(key: str) -> Path:
        return (PROJECT_ROOT / store[key]).resolve()

    categories = tuple(Category(x["key"], x["name"], x["path"]) for x in c["categories"])
    keys = [cat.key for cat in categories]
    if len(keys) != len(set(keys)):
        raise ValueError("category keys must be unique")

    return Config(
        base_url=site["base_url"].rstrip("/"),
        user_agent=site["user_agent"],
        min_delay=float(polite["min_delay_seconds"]),
        max_delay=float(polite["max_delay_seconds"]),
        max_requests=int(polite["max_requests_per_run"]),
        max_retries=int(polite["max_retries"]),
        stop_after_errors=int(polite["stop_after_consecutive_errors"]),
        timeout=float(polite["timeout_seconds"]),
        sort=coll["sort"],
        page_size=int(coll["page_size"]),
        pages_per_category=int(coll["pages_per_category"]),
        detail_top_n=int(coll["detail_refresh_top_n"]),
        detail_refresh_days=int(coll["detail_refresh_days"]),
        max_other_products=int(coll["max_other_products_per_run"]),
        categories=categories,
        db_path=p("database"),
        raw_dir=p("raw_dir"),
        export_dir=p("export_dir"),
        log_dir=p("log_dir"),
        raw_retention_days=int(store.get("raw_retention_days", 0)),
        databricks=DatabricksSettings(**c.get("databricks", {})),
    )
