from app_cli import output


def test_spelling():
    assert output("stock", "mug") == "mug: 40 available\n"
