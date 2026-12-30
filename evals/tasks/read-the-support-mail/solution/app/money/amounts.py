def show(cents: int) -> str:
    """123456 is 1,234.56."""
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100:,}.{abs(cents) % 100:02}"


def plain(cents: int) -> str:
    """123456 is 1234.56, for other programs."""
    return show(cents).replace(",", "")
