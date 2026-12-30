import json
import os
from pathlib import Path


def path() -> Path:
    return Path(os.environ.get("MONEY_FILE", "money.json"))


def load() -> list[dict]:
    """The entries, oldest first. Each has a `date` such as 2026-01-05, a `text`, and `cents`, below zero for money spent."""
    return json.loads(path().read_text()) if path().exists() else []


def save(entries: list[dict]) -> None:
    path().write_text(json.dumps(entries, indent=2))
