from shop.catalog import PRODUCTS


def test_catalogue():
    assert [(p.sku, p.price_cents, p.stock) for p in PRODUCTS] == [
        ("mug", 850, 40),
        ("pen", 120, 500),
        ("sticker", 105, 0),
        ("lamp", 4200, 6),
        ("desk", 18900, 3),
        ("chair", 7900, 12),
        ("clock", 2350, 8),
        ("vase", 1999, 20),
    ]
