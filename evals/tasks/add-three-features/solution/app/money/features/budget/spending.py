"""What was budgeted, moved, spent and carried over."""

from functools import cache

from ... import categories, dates


class Budget:
    def __init__(self, data: dict, entries: list[dict]):
        self.data = data
        self.words = sorted(data["words"], key=lambda word: (-len(word), word))
        self.spent = [spent for entry in entries if (spent := self._spent(entry))]  # (day, category, cents)
        self.carried = cache(self._carried)

    def _spent(self, entry: dict) -> tuple[str, str, int] | None:
        own = next((self.data["words"][word] for word in self.words if word in entry["text"].lower()), None)
        if entry["cents"] >= 0 and own is None:
            return None
        return entry["date"], own or categories.of(entry["text"]), -entry["cents"]

    def spent_in(self, category: str, month: str, until: str = "9999") -> int:
        """What was spent in a month, or only up to a day of it."""
        return sum(cents for day, of, cents in self.spent if of == category and day.startswith(month) and day <= until)

    def categories(self, month: str) -> list[str]:
        """Those with a budget in that month."""
        return sorted(category for category, months in self.data["set"].items() if min(months) <= month)

    def setting(self, category: str, month: str) -> dict:
        months = self.data["set"][category]
        return months[max(since for since in months if since <= month)]

    def moved(self, category: str, month: str) -> int:
        moves = [move for move in self.data["moves"] if move["month"] == month]
        return sum(m["cents"] for m in moves if m["to"] == category) - sum(m["cents"] for m in moves if m["from"] == category)

    def _carried(self, category: str, month: str) -> int:
        carried, at = 0, min(self.data["set"][category])
        while at < month:
            setting = self.setting(category, at)
            left = setting["cents"] + carried + self.moved(category, at) - self.spent_in(category, at)
            carried, at = min(left, 0) if setting["fresh"] else left, dates.later(at, 1)
        return carried

    def available(self, category: str, month: str) -> int:
        return self.setting(category, month)["cents"] + self.carried(category, month) + self.moved(category, month)

    def left(self, category: str, month: str) -> int:
        return self.available(category, month) - self.spent_in(category, month)
