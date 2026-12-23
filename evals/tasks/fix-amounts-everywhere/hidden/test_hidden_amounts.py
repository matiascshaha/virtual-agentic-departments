from app_cli import output


def test_receipt():
    assert [line.split()[-1] for line in output("receipt", "sticker", "sticker").splitlines()] == ["2.10", "2.10"]
    assert output("receipt", "sticker").split()[-1] == "1.05"


def test_list():
    assert dict(line.split() for line in output("list").splitlines()) == {
        "mug": "8.50",
        "pen": "1.20",
        "sticker": "1.05",
        "lamp": "42.00",
        "desk": "189.00",
    }
