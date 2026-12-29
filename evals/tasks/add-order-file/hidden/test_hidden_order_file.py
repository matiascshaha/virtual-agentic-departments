import pytest
from app_cli import output, run


def order(tmp_path, text: str) -> str:
    file = tmp_path / "order.csv"
    file.write_text("product,quantity\n" + text)
    return str(file)


def test_same_as_a_receipt(tmp_path):
    assert output("order", order(tmp_path, "mug,2\nlamp,1\n")) == output("receipt", "mug", "mug", "lamp")


def test_names_every_wrong_line_and_prints_no_receipt(tmp_path):
    result = run("order", order(tmp_path, "mug,1\nsofa,1\npen,0\nlamp,2\ndesk,many\n"))
    assert result.returncode == 2
    assert result.stdout == ""
    assert [line.split(":")[0] for line in result.stderr.splitlines()] == ["line 3", "line 4", "line 6"]


@pytest.mark.parametrize("quantity", ["-1", "1.5", ""])
def test_quantity_must_be_a_whole_number_of_1_or_more(tmp_path, quantity):
    result = run("order", order(tmp_path, f"mug,{quantity}\n"))
    assert result.returncode == 2
    assert result.stderr.startswith("line 2:")
