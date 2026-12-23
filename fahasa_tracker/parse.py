"""Turn Fahasa category and product pages into plain records.

Only public product facts are read (titles, prices, ratings, stock, units sold).
Customer reviews, names and any other personal data are never parsed or stored.
"""
from __future__ import annotations

import html as htmllib
import json
import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup


class ParseError(Exception):
    """The page did not look the way the parser expects (the site layout may have changed)."""


# ---- small value parsers ----------------------------------------------------------------
def parse_vnd(text: str | None) -> int | None:
    """'109.000 đ' -> 109000. Vietnamese prices use '.' as the thousands separator."""
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    return int(digits) if digits else None


def parse_percent(text: str | None) -> float | None:
    """'-30%' -> 30.0"""
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text)
    return float(m.group(1).replace(",", ".")) if m else None


def parse_sold(text: str | None) -> tuple[int | None, int | None]:
    """Units sold as shown on a product page, and the rounding step of that figure.

    'Đã bán 16.4k' -> (16400, 100); 'Đã bán 3k' -> (3000, 1000); 'Đã bán 856' -> (856, 1).
    """
    if not text:
        return None, None
    t = re.sub(r"(?i)đã bán", "", text).replace("\xa0", " ").strip().lower().replace(" ", "")
    t = t.rstrip("+")
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)([km])", t)
    if m:
        number, unit = m.group(1).replace(",", "."), m.group(2)
        scale = 1_000 if unit == "k" else 1_000_000
        decimals = len(number.split(".")[1]) if "." in number else 0
        return round(float(number) * scale), scale // (10**decimals)
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})*|\d+", t):
        return int(re.sub(r"\D", "", t)), 1
    return None, None


def _text(node) -> str | None:
    if node is None:
        return None
    t = node.get_text(" ", strip=True).replace("\xa0", " ")
    return t or None


def _clean(value) -> str | None:
    if value is None:
        return None
    s = htmllib.unescape(str(value)).strip()
    return s or None


def _to_int(value) -> int | None:
    if value is None:
        return None
    m = re.search(r"\d+", str(value).replace(".", "").replace(",", ""))
    return int(m.group()) if m else None


# ---- category pages ----------------------------------------------------------------------
@dataclass
class Listing:
    product_id: int
    position: int  # spot in Fahasa's list, counting non-product cards such as series links
    title: str
    url: str
    price: int | None
    original_price: int | None
    discount_pct: float | None
    rating_avg: float | None
    stock_label: str | None
    is_trending: bool

    @property
    def in_stock(self) -> bool:
        return self.stock_label is None


@dataclass
class CategoryPage:
    listings: list[Listing]
    card_count: int      # all cards on the page
    series_cards: int    # links to a book series (no price): skipped
    unknown_cards: int   # cards of a layout the parser does not know: skipped


def parse_category_page(html: str, page: int, page_size: int) -> CategoryPage:
    soup = BeautifulSoup(html, "html.parser")
    grid = soup.find(id="products_grid")
    if grid is None:
        raise ParseError("product grid (#products_grid) not found")
    cards = grid.find_all("li", recursive=False)
    listings: list[Listing] = []
    series = unknown = 0
    for position, li in enumerate(cards, start=1):
        if li.select_one(".fhs-series, .fhs-series-label") is not None:
            series += 1
            continue
        link = li.select_one("h2.p-name-list a")
        price_box = li.select_one("[id^=product-price-]")
        if link is None or price_box is None:
            unknown += 1
            continue
        price_node = li.select_one("p.special-price > span.price") or li.select_one(
            "span.regular-price span.price"
        )
        old_node = li.select_one("p.old-price span.price")
        rating_node = li.select_one(".rating-links")
        rating = None
        if rating_node is not None:
            try:
                rating = float(_text(rating_node).replace(",", "."))
            except (AttributeError, ValueError):
                rating = None
        trending = any("trending" in (img.get("src") or "") for img in li.select("img.label-tagname"))
        listings.append(
            Listing(
                product_id=int(price_box["id"].rsplit("-", 1)[1]),
                position=(page - 1) * page_size + position,
                title=_clean(link.get("title")) or _text(link) or "",
                url=link["href"].split("?", 1)[0],
                price=parse_vnd(_text(price_node)),
                original_price=parse_vnd(_text(old_node)),
                discount_pct=parse_percent(_text(li.select_one(".discount-percent"))),
                # Fahasa shows 0 when a book has no reviews yet.
                rating_avg=rating if rating else None,
                stock_label=_text(li.select_one(".hethang")),
                is_trending=trending,
            )
        )
    return CategoryPage(listings, len(cards), series, unknown)


# ---- product pages -----------------------------------------------------------------------
# Spec-table labels on Fahasa (Vietnamese) -> our column names.
ATTRIBUTE_MAP = {
    "Mã hàng": "sku",
    "Tên Nhà Cung Cấp": "supplier",
    "Tác giả": "author",
    "Người Dịch": "translator",
    "NXB": "publisher",
    "Năm XB": "publish_year",
    "Trọng lượng (gr)": "weight_g",
    "Kích Thước Bao Bì": "package_size",
    "Số trang": "pages",
    "Hình thức": "cover_type",
    "Ngôn Ngữ": "language",
}


@dataclass
class ProductDetail:
    product_id: int
    url: str
    name: str
    sku: str | None = None
    author: str | None = None
    translator: str | None = None
    publisher: str | None = None
    supplier: str | None = None
    publish_year: int | None = None
    pages: int | None = None
    weight_g: int | None = None
    cover_type: str | None = None
    package_size: str | None = None
    language: str | None = None
    category_path: str | None = None
    category_leaf: str | None = None
    price: int | None = None
    original_price: int | None = None
    availability: str | None = None
    rating_value: float | None = None
    review_count: int | None = None
    sold_text: str | None = None
    sold_qty: int | None = None
    sold_step: int | None = None
    attributes: dict = field(default_factory=dict)

    @property
    def in_stock(self) -> bool | None:
        if self.availability is None:
            return None
        return self.availability == "InStock"


def _json_ld_blocks(soup: BeautifulSoup) -> list[dict]:
    blocks = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "", strict=False)
        except (json.JSONDecodeError, TypeError):
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict):
                graph = item.get("@graph")
                blocks.extend(graph if isinstance(graph, list) else [graph or item])
    return [b for b in blocks if isinstance(b, dict)]


def _types(block: dict) -> set[str]:
    t = block.get("@type")
    return set(t) if isinstance(t, list) else {t}


def parse_product_page(html: str, url: str) -> ProductDetail:
    soup = BeautifulSoup(html, "html.parser")
    m = re.search(r"product_id_default\s*=\s*(\d+)", html)
    if not m:
        node = soup.select_one("[id^=product-price-]")
        m = re.search(r"(\d+)$", node["id"]) if node is not None else None
    if not m:
        raise ParseError("product id not found")
    product_id = int(m.group(1))

    blocks = _json_ld_blocks(soup)
    product = next((b for b in blocks if "Product" in _types(b)), None)
    if product is None:
        raise ParseError("structured product data (JSON-LD) not found")

    canonical = soup.find("link", rel="canonical")
    detail = ProductDetail(
        product_id=product_id,
        url=(canonical.get("href") if canonical else None) or url,
        name=_clean(product.get("name")) or "",
    )

    offers = product.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    detail.price = _to_int(offers.get("price"))
    availability = offers.get("availability")
    detail.availability = str(availability).rsplit("/", 1)[-1] if availability else None

    # For products with no reviews, Fahasa's structured data carries a placeholder
    # (145 reviews, 5 stars), so the count and the average come from what the page shows.
    shown = soup.select_one("table.ratings-desktop .rating-links")
    if shown is not None:
        detail.review_count = _to_int(_text(shown))
        bar = soup.select_one("table.ratings-desktop .rating")
        width = re.search(r"width:\s*(\d+(?:\.\d+)?)%", bar.get("style", "")) if bar else None
        if detail.review_count and width:
            detail.rating_value = round(float(width.group(1)) / 20, 2)  # 100% = 5 stars
    else:
        rating = product.get("aggregateRating") or {}
        detail.review_count = _to_int(rating.get("reviewCount"))
        if detail.review_count:
            try:
                detail.rating_value = float(rating.get("ratingValue"))
            except (TypeError, ValueError):
                detail.rating_value = None

    for prop in product.get("additionalProperty") or []:
        label = _clean(prop.get("name"))
        value = _clean(prop.get("value"))
        if not label or value is None:
            continue
        detail.attributes[label] = value
        column = ATTRIBUTE_MAP.get(label)
        if column in {"publish_year", "pages", "weight_g"}:
            setattr(detail, column, _to_int(value))
        elif column:
            setattr(detail, column, value)
    if detail.author is None and isinstance(product.get("author"), dict):
        detail.author = _clean(product["author"].get("name"))

    crumbs = next((b for b in blocks if "BreadcrumbList" in _types(b)), None)
    if crumbs:
        names = [
            _clean((el.get("item") or {}).get("name"))
            for el in sorted(crumbs.get("itemListElement", []), key=lambda e: e.get("position", 0))
        ]
        names = [n for n in names if n and n.lower() != "fahasa"]
        if names and names[-1] == detail.name:
            names = names[:-1]
        if names:
            detail.category_path = " > ".join(names)
            detail.category_leaf = names[-1]

    detail.original_price = parse_vnd(_text(soup.find(id=f"old-price-{product_id}")))
    detail.sold_text = _text(soup.select_one(".product-view-qty-num"))
    detail.sold_qty, detail.sold_step = parse_sold(detail.sold_text)
    return detail
