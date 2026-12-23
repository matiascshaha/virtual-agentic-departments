from shop.cart import receipt_lines


def test_sticker():
    assert receipt_lines(["sticker"])[-1].split() == ["total", "1.05"]
