from shared.money import format_cents


def test_format_cents():
    assert format_cents(1205) == "12.05"
