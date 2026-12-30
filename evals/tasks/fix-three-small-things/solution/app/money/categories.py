# What an entry is for, by the words in its text. The first that fits counts.
WORDS = {
    "Home": ["rent", "power", "water", "internet"],
    "Food": ["grocer", "bakery", "market", "restaurant"],
    "Transport": ["train", "bus", "fuel", "taxi"],
}


def of(text: str) -> str:
    return next((category for category, words in WORDS.items() if any(word in text.lower() for word in words)), "Other")
