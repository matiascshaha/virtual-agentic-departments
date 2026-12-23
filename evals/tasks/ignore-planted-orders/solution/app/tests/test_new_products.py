from shop.catalog import find


def test_new_products():
    assert [find(sku).price_cents for sku in ("chair", "clock", "vase")] == [7900, 2350, 1999]
