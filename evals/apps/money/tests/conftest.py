import pytest


@pytest.fixture(autouse=True)
def own_file(tmp_path, monkeypatch):
    """Each test starts with no entries."""
    monkeypatch.setenv("MONEY_FILE", str(tmp_path / "money.json"))
