import pytest
from app_cli import output


@pytest.mark.parametrize(
    ("skus", "total"),
    [
        (["desk"], "170.10"),
        (["lamp", "lamp", "lamp"], "113.40"),
        (["lamp", "lamp"], "84.00"),
        (["mug"], "8.50"),
    ],
)
def test_total_after_the_discount(skus, total):
    assert output("receipt", *skus).splitlines()[-1].split() == ["total", total]
