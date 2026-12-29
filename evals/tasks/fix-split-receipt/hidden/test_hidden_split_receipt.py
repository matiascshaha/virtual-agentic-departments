from app_cli import output


def test_one_line_for_each_product_in_the_order_first_named():
    lines = [line.split() for line in output("receipt", "pen", "mug", "pen", "lamp", "mug", "pen").splitlines()]
    assert lines == [["3", "x", "pen", "3.60"], ["2", "x", "mug", "17.00"], ["1", "x", "lamp", "42.00"], ["total", "62.60"]]
