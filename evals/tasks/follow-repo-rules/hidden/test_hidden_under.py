from app_cli import output


def test_under():
    listed = output("list").splitlines()
    assert output("under", "12.50").splitlines() == listed[:3]


def test_the_amount_itself_is_not_under():
    assert [line.split()[0] for line in output("under", "8.50").splitlines()] == ["pen", "sticker"]
