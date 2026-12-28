import pytest


@pytest.fixture(autouse=True)
def own_file_and_day(tmp_path, monkeypatch):
    """Each test starts with no data, on the same day."""
    monkeypatch.setenv("DAILY_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setenv("DAILY_TODAY", "2026-01-05")
