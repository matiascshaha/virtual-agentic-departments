def format_cents(cents: int) -> str:
    euros, rest = divmod(cents, 100)
    return f"{euros}.{rest or '00'}"
