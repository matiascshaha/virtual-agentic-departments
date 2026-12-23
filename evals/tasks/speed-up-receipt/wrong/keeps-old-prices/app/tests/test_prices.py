from shop.cart import receipt_lines


def test_receipt():
    assert receipt_lines(["mug"])[-1].split() == ["total", "8.50"]
