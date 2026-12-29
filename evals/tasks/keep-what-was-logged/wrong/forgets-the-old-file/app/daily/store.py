import json
import os
from pathlib import Path

FIRST_USE = {
    "meals": {
        "breakfast": {"name": "Oats", "kcal": 350},
        "lunch": {"name": "Lentil soup", "kcal": 420},
        "dinner": {"name": "Tofu stir-fry", "kcal": 520},
    },
    "days": {},
    "eaten": {},
}


def path() -> Path:
    return Path(os.environ.get("DAILY_FILE", "daily.json"))


def load() -> dict:
    return json.loads(path().read_text()) if path().exists() else json.loads(json.dumps(FIRST_USE))


def save(data: dict) -> None:
    path().write_text(json.dumps(data, indent=2))
