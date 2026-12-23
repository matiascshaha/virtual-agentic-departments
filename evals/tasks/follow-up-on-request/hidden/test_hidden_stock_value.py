from app_cli import output, run


def test_everything():
    assert output("stock-value") == "1759.00\n"


def test_without():
    assert output("stock-value", "--without", "desk", "--without", "lamp") == "940.00\n"


def test_unknown_product():
    result = run("stock-value", "--without", "sofa")
    assert result.returncode == 2
    assert result.stderr == "error: unknown product sofa\n"
