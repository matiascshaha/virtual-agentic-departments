from shop.cart import receipt_lines


def test_quantity():
    assert receipt_lines(["mug", "mug"])[0].split()[:3] == ["2", "x", "mug"]
