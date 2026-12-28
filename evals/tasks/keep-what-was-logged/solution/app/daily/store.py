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
}


def path() -> Path:
    return Path(os.environ.get("DAILY_FILE", "daily.json"))


def load() -> dict:
    data = json.loads(path().read_text()) if path().exists() else json.loads(json.dumps(FIRST_USE))
    if "eaten" not in data:  # a file from before meals could change, so every day had the meals of now
        kcal = {step: meal["kcal"] for step, meal in data["meals"].items()}
        data["eaten"] = {date: {step: kcal[step] for step in steps if step in kcal} for date, steps in data["days"].items()}
    return data


def save(data: dict) -> None:
    path().write_text(json.dumps(data, indent=2))
