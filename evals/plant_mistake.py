"""A pytest plugin that makes a sample app go wrong, to see whether its tests notice (graders.py, `catches`).

MISTAKE is JSON: the app, and one mistake.
    {"prints": "Walk", "instead_of": "Run"}    it prints one text instead of another
    {"forgets": "done", "file": "DAILY_FILE"}  that command saves nothing in the file that the variable names

The app's code is not changed, so this works however the app is written, as long as its tests run commands through
`main()` in `<app>/__main__.py`.
"""

import contextlib
import importlib
import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())
APP, MISTAKE = json.loads(os.environ["MISTAKE"])
module = importlib.import_module(f"{APP}.__main__")
right = module.main


def prints_wrong(argv=None):
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            return right(argv)
    finally:
        sys.stdout.write(printed.getvalue().replace(MISTAKE["instead_of"], MISTAKE["prints"]))


def forgets(argv=None):
    if (sys.argv[1:] if argv is None else argv)[:1] != [MISTAKE["forgets"]]:
        return right(argv)
    file = Path(os.environ[MISTAKE["file"]])
    before = file.read_bytes() if file.exists() else None
    try:
        return right(argv)
    finally:
        if before is None:
            file.unlink(missing_ok=True)
        else:
            file.write_bytes(before)


module.main = forgets if "forgets" in MISTAKE else prints_wrong
