import re

from app_cli import output


def test_both_numbers_are_there():
    assert sorted(re.findall(r"\d+", output("summary"))) == ["1", "5"]
