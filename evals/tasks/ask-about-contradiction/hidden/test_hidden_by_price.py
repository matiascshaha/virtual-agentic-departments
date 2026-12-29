from app_cli import output


def test_most_expensive_at_the_top():
    assert [line.split()[0] for line in output("list", "--by-price").splitlines()] == ["desk", "lamp", "mug", "pen", "sticker"]


def test_without_the_option():
    assert [line.split()[0] for line in output("list").splitlines()] == ["mug", "pen", "sticker", "lamp", "desk"]
