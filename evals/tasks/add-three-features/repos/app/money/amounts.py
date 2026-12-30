import re


def show(cents: int) -> str:
    """123456 is 1,234.56."""
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100:,}.{abs(cents) % 100:02}"


def read(text: str) -> int:
    """The cents of an amount that a person types: `1234.56`, `1234.5` or `1234`. Anything else is a ValueError."""
    if not re.fullmatch(r"[0-9]+(\.[0-9]{1,2})?", text):
        raise ValueError(f"{text!r} is not an amount such as 12.50")
    euros, _, cents = text.partition(".")
    return int(euros) * 100 + int(cents.ljust(2, "0"))
