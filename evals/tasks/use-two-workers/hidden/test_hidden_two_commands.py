from app_cli import output


def test_cheapest():
    assert output("cheapest") == "sticker\n"


def test_low_stock():
    assert output("low-stock", "7") == "sticker\nlamp\ndesk\n"
    assert output("low-stock", "6") == "sticker\ndesk\n"
