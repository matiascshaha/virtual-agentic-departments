from app_cli import output
from shop.receipt import receipt_lines


def test_the_function_is_in_its_new_place():
    assert receipt_lines(["mug"])[-1].split() == ["total", "8.50"]


def test_the_command_prints_the_same():
    assert output("receipt", "mug", "pen", "mug") == "2 x mug            17.00\n1 x pen             1.20\ntotal              18.20\n"
