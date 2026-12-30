"""One package for each feature with commands of its own: `money/features/loan/` is `python -m money loan`.

It has two functions. `add_to(parser)` says what the command takes. `run(args)` does it and returns the lines to print, or raises
Refused with the reason, and then nothing may have changed.
"""

import importlib
import json
import pkgutil
from pathlib import Path
from types import ModuleType

from .. import store


class Refused(Exception):
    """The command cannot be done. The text says why."""


def names() -> list[str]:
    return sorted(module.name for module in pkgutil.iter_modules(__path__) if module.ispkg)


def get(name: str) -> ModuleType:
    return importlib.import_module(f"{__name__}.{name}")


def _file(name: str) -> Path:
    return store.path().with_name(f"{name}.json")


def load(name: str, empty: dict) -> dict:
    """What a feature has saved, or `empty` before it has saved anything."""
    return json.loads(_file(name).read_text()) if _file(name).exists() else empty


def save(name: str, data: dict) -> None:
    _file(name).write_text(json.dumps(data, indent=2))
