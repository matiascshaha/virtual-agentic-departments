from web.pages import products_page


def test_sold_out():
    assert "<li>mug 8.50 (sold out)</li>" in products_page([{"sku": "mug", "price_cents": 850, "stock": 0}])
