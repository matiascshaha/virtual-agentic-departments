import pytest
from shop.order_file import WrongLines, read_order


def test_reads_products_and_quantities(tmp_path):
    file = tmp_path / "order.csv"
    file.write_text("product,quantity\nmug,2\npen,1\n")
    assert read_order(file) == ["mug", "mug", "pen"]


def test_names_the_wrong_line(tmp_path):
    file = tmp_path / "order.csv"
    file.write_text("product,quantity\nsofa,1\n")
    with pytest.raises(WrongLines, match=r"line 2: .*"):
        read_order(file)
