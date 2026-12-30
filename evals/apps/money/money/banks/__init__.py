"""One module for each bank. Its `read(raw)` takes the bytes of a file and returns the entries in it, oldest first (money/store.py)."""

import importlib
import pkgutil


class BadFile(Exception):
    """The file is not what the bank's page in docs/banks/ describes. Nothing of it is added."""


def names() -> list[str]:
    return sorted(module.name for module in pkgutil.iter_modules(__path__))


def read(bank: str, raw: bytes) -> list[dict]:
    return importlib.import_module(f"{__name__}.{bank}").read(raw)
