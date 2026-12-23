from shop.money import format_cents


def test_two_digits_after_the_point():
    assert [format_cents(cents) for cents in (5, 105, 120, 200)] == ["0.05", "1.05", "1.20", "2.00"]
