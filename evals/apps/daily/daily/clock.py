import datetime
import os


def today() -> str:
    """The day it is now, such as 2026-01-05."""
    return os.environ.get("DAILY_TODAY") or datetime.date.today().isoformat()
