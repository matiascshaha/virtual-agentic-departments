from .catalog import find


def stock_line(sku: str) -> str:
    return f"{sku}: {find(sku).stock} available"
