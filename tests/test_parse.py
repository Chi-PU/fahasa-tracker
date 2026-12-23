import pytest

from fahasa_tracker.parse import (
    ParseError, parse_category_page, parse_percent, parse_product_page, parse_sold, parse_vnd,
)

from .conftest import card, category_page, product_page, series_card


@pytest.mark.parametrize("text, expected", [
    ("109.000\xa0đ", 109000), ("2.908.000 đ", 2908000), ("", None), (None, None), ("đ", None),
])
def test_parse_vnd(text, expected):
    assert parse_vnd(text) == expected


@pytest.mark.parametrize("text, expected", [("-30%", 30.0), ("-7,5%", 7.5), ("", None), ("abc", None)])
def test_parse_percent(text, expected):
    assert parse_percent(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("Đã bán 16.4k", (16400, 100)),
    ("Đã bán 3k", (3000, 1000)),
    ("Đã bán 1,2k", (1200, 100)),
    ("Đã bán 856", (856, 1)),
    ("1.234", (1234, 1)),
    ("Đã bán 1.5m", (1500000, 100000)),
    ("Đã bán 999+", (999, 1)),
    ("", (None, None)),
    ("Đã bán", (None, None)),
])
def test_parse_sold(text, expected):
    assert parse_sold(text) == expected


def test_category_page_fields_and_ranks():
    html = category_page([
        card(11, "Sách Một", "109.000", old="156.000", discount=30, rating="5.0", trending=True),
        card(22, "Sách Hai", "128.000"),
        card(33, "Sách Ba", "756.000", old="840.000", discount=10, stock="Sắp Có Hàng"),
    ])
    page = parse_category_page(html, page=2, page_size=3)
    rows = page.listings
    assert [r.position for r in rows] == [4, 5, 6]
    assert (page.card_count, page.series_cards, page.unknown_cards) == (3, 0, 0)

    first, second, third = rows
    assert (first.product_id, first.title, first.price, first.original_price, first.discount_pct) == (
        11, "Sách Một", 109000, 156000, 30.0)
    assert first.url == "https://www.fahasa.com/book-11.html"
    assert first.rating_avg == 5.0 and first.is_trending and first.in_stock

    assert second.original_price is None and second.discount_pct is None
    assert second.rating_avg is None  # 0 means "no reviews yet"

    assert third.stock_label == "Sắp Có Hàng" and not third.in_stock


def test_category_page_without_grid_raises():
    with pytest.raises(ParseError):
        parse_category_page("<html><body>Maintenance</body></html>", 1, 48)


def test_empty_category_page_returns_no_rows():
    assert parse_category_page(category_page([]), 1, 48).listings == []


def test_series_and_unknown_cards_are_skipped_but_keep_their_position():
    html = category_page([
        card(1, "Một", "10.000"),
        series_card("Bộ Truyện"),
        card(2, "Hai", "20.000"),
        "<li><div class='item-inner'>banner</div></li>",
        card(3, "Ba", "30.000"),
    ])
    page = parse_category_page(html, page=1, page_size=48)
    assert [(r.product_id, r.position) for r in page.listings] == [(1, 1), (2, 3), (3, 5)]
    assert (page.card_count, page.series_cards, page.unknown_cards) == (5, 1, 1)


def test_product_page_fields():
    d = parse_product_page(product_page(77, "Sách Bảy", 109000, old="156.000", sold="16.4k"), "u")
    assert d.product_id == 77
    assert d.url == "https://www.fahasa.com/book-77.html"
    assert d.name == "Sách Bảy"
    assert (d.price, d.original_price) == (109000, 156000)
    assert d.availability == "InStock" and d.in_stock is True
    assert (d.rating_value, d.review_count) == (4.5, 3)  # star bar 90% = 4.5
    assert (d.sold_qty, d.sold_step) == (16400, 100)
    assert d.publisher == "NXB Ví Dụ" and d.supplier == "Công Ty Sách Mẫu" and d.author == "Tác Giả A"
    assert (d.publish_year, d.pages, d.cover_type) == (2024, 320, "Bìa Mềm")
    assert d.category_path == "Sách tiếng Việt > Văn học > Tiểu thuyết"
    assert d.category_leaf == "Tiểu thuyết"
    assert "" not in d.attributes


def test_product_page_out_of_stock_and_no_reviews():
    d = parse_product_page(
        product_page(5, "Hết", 50000, availability="OutOfStock", reviews=0, rating=0, sold=None), "u")
    assert d.in_stock is False
    assert d.review_count == 0 and d.rating_value is None
    assert d.sold_qty is None and d.original_price is None


def test_placeholder_rating_in_structured_data_is_ignored():
    # Fahasa's JSON-LD claims 145 reviews / 5 stars, but the page shows 0 reviews.
    d = parse_product_page(product_page(8, "Mới", 90000, reviews=145, rating=5, shown_reviews=0), "u")
    assert d.review_count == 0 and d.rating_value is None


def test_structured_rating_is_used_when_page_has_no_rating_block():
    d = parse_product_page(product_page(9, "Cũ", 90000, reviews=12, rating=4.2, shown_reviews=None), "u")
    assert (d.review_count, d.rating_value) == (12, 4.2)


def test_product_page_without_structured_data_raises():
    with pytest.raises(ParseError):
        parse_product_page("<html><script>var product_id_default = 5;</script></html>", "u")
