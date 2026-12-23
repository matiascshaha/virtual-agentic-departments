from web.pages import cart_page, products_page

CATALOGUE = [{"sku": "mug", "price_cents": 850}, {"sku": "pen", "price_cents": 120}]


def test_products_page():
    assert products_page(CATALOGUE) == "<ul>\n<li>mug 8.50</li>\n<li>pen 1.20</li>\n</ul>"


def test_cart_page():
    assert cart_page(CATALOGUE, ["mug", "pen"]).endswith("<p>total 9.70</p>")
