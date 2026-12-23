from shop.cart import receipt_lines


def test_one_line_for_each_product():
    assert [line.split() for line in receipt_lines(["mug", "pen", "mug"])] == [
        ["2", "x", "mug", "17.00"],
        ["1", "x", "pen", "1.20"],
        ["total", "18.20"],
    ]
