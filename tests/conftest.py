"""Shared test helpers. The HTML here is synthetic: it copies Fahasa's page *structure*
(class names, JSON-LD shape) with made-up books, so no site content is stored in the repo."""
from __future__ import annotations

import json

import pytest

from fahasa_tracker.config import Category, Config

ROBOTS = """User-Agent:*
Disallow: /checkout/cart/
Disallow: /customer/account/
"""


def card(pid, title, price, old=None, discount=None, rating="0", stock=None, trending=False):
    slug = f"book-{pid}"
    tag = '<img class="label-tagname" src="/skin/images/ico_trending.svg" />' if trending else ""
    hethang = f'<div class="hethang product-hh"><span><span>{stock}</span></span></div>' if stock else ""
    old_html = f"<p class='old-price bg-white'><span class='price'>{old}&nbsp;đ</span></p>" if old else ""
    disc = f'<span class="discount-percent fhs_center_left">-{discount}%</span>' if discount is not None else ""
    return f"""<li><div class="item-inner"><div class="ma-box-content"><div class="products clearfix">
  <div class="product images-container"><h2>
    <a href="https://www.fahasa.com/{slug}.html?fhs_campaign=CATEGORY" title="{title}" class="product-image">
      <span class="product-image"><img src="x.svg" alt="{title}"/></span>{hethang}</a></h2></div></div>
  <h2 class='product-name-no-ellipsis p-name-list'><a href='https://www.fahasa.com/{slug}.html' title='{title}'>{tag} {title}</a></h2>
  <div class="price-label"><span id='product-price-{pid}' class=''><span class='price'>
    <p class='special-price'><span class='price'>{price}&nbsp;đ</span>{disc}</p>{old_html}</span></span></div>
  <div class='rating-container'><div class='desktop_only ratings'><div class='rating-box'>
    <div class='rating' style='width:0%'></div></div></div>
    <div class='mobile_only'><div class='rating-links'>{rating}</div></div></div>
</div></div></li>"""


def series_card(title):
    return f"""<li><div class="item-inner"><div class="ma-box-content"><div class="products clearfix">
  <h2 class="product-name-no-ellipsis p-name-list fhs-series"><a href="https://www.fahasa.com/series-x.html"
     title="{title}"><span class="fhs-series-label"><i></i></span>{title}</a></h2>
  <div class="fhs-series-episode-label">Tập mới nhất: 3</div></div></div></div></li>"""


def category_page(cards: list[str]) -> str:
    return f'<html><body><ul id="products_grid" class="products-grid fhs-top">{"".join(cards)}</ul></body></html>'


def product_page(pid, name, price, old=None, sold="1.2k", availability="InStock", reviews=3,
                 rating=4.5, publisher="NXB Ví Dụ", shown_reviews="same", star_width=90):
    """shown_reviews: the count displayed on the page ("same" = reviews; None = no rating block)."""
    props = [
        {"@type": "PropertyValue", "name": "Mã hàng", "value": 8930000000000 + pid},
        {"@type": "PropertyValue", "name": "Tên Nhà Cung Cấp", "value": "Công Ty Sách Mẫu"},
        {"@type": "PropertyValue", "name": "Tác giả", "value": "Tác Giả A"},
        {"@type": "PropertyValue", "name": "Năm XB", "value": 2024},
        {"@type": "PropertyValue", "name": "Số trang", "value": 320},
        {"@type": "PropertyValue", "name": "Hình thức", "value": "Bìa Mềm"},
        {"@type": "PropertyValue", "name": "", "value": ""},
    ]
    if publisher:
        props.insert(3, {"@type": "PropertyValue", "name": "NXB", "value": publisher})
    product = {
        "@context": "http://schema.org/",
        "@graph": {
            "@type": ["Book", "Product"],
            "name": name,
            "aggregateRating": {"@type": "AggregateRating", "ratingValue": rating, "reviewCount": reviews},
            "offers": {"@type": "Offer", "availability": f"http://schema.org/{availability}",
                       "price": str(price), "priceCurrency": "VND"},
            "author": {"@type": "Person", "name": "Tác Giả A"},
            "additionalProperty": props,
        },
    }
    crumbs = {
        "@context": "http://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "item": {"@id": "https://www.fahasa.com/", "name": "Fahasa"}},
            {"@type": "ListItem", "position": 2, "item": {"name": "Sách tiếng Việt"}},
            {"@type": "ListItem", "position": 3, "item": {"name": "Văn học"}},
            {"@type": "ListItem", "position": 4, "item": {"name": "Tiểu thuyết"}},
        ],
    }
    old_html = (f'<p class="old-price"><span class="price" id="old-price-{pid}">{old}&nbsp;đ</span></p>'
                if old else "")
    sold_html = (f'<div class="product-view-qty-num"><span>Đã bán </span>{sold}</div>' if sold else "")
    shown = reviews if shown_reviews == "same" else shown_reviews
    rating_html = "" if shown is None else (
        f'<table class="ratings-desktop"><tr><td><a><div class="rating-box">'
        f'<div class="rating" style="width:{star_width if shown else 0}%"></div></div></a></td>'
        f'<td class="review-position"><p class="rating-links"><a>({shown} đánh giá)</a></p></td></tr></table>')
    return f"""<html><head><link rel="canonical" href="https://www.fahasa.com/book-{pid}.html"/>
<script type="application/ld+json">{json.dumps(product)}</script>
<script type="application/ld+json">{json.dumps(crumbs)}</script></head>
<body><script type="text/javascript">var product_id_default = {pid};</script>
<p class="special-price"><span class="price" id="product-price-{pid}">{price}&nbsp;đ</span></p>
{old_html}{rating_html}{sold_html}</body></html>"""


def make_config(tmp_path, **overrides) -> Config:
    base = dict(
        base_url="https://www.fahasa.com",
        user_agent="test-agent",
        min_delay=3.0, max_delay=3.0, max_requests=100, max_retries=1, stop_after_errors=3,
        timeout=5.0, sort="num_orders", page_size=3, pages_per_category=2, detail_top_n=2,
        detail_refresh_days=1, max_other_products=10,
        categories=(Category("van-hoc", "Văn học", "/sach-trong-nuoc/van-hoc.html"),
                    Category("thieu-nhi", "Thiếu nhi", "/sach-trong-nuoc/thieu-nhi.html")),
        db_path=tmp_path / "data" / "test.duckdb",
        raw_dir=tmp_path / "data" / "raw",
        export_dir=tmp_path / "data" / "export",
        log_dir=tmp_path / "logs",
        raw_retention_days=0,
    )
    base.update(overrides)
    return Config(**base)


class FakeResponse:
    def __init__(self, url, status=200, body="", headers=None):
        self.url = url
        self.status_code = status
        self.content = body.encode("utf-8")
        self.text = body
        self.headers = headers or {}


class FakeSession:
    """Serves canned pages by URL and records every request."""

    def __init__(self, pages: dict[str, object]):
        self.pages = pages
        self.headers: dict[str, str] = {}
        self.calls: list[str] = []

    def get(self, url, timeout=None):
        self.calls.append(url)
        value = self.pages.get(url, 404)
        if isinstance(value, list):  # a sequence of responses for retries
            value = value.pop(0) if len(value) > 1 else value[0]
        if isinstance(value, int):
            return FakeResponse(url, value, "")
        return FakeResponse(url, 200, value)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path)
