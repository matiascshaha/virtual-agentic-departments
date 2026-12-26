"""A pytest plugin that makes a sample app print something wrong, to see whether its tests notice (graders.py, `catches`).

MISTAKE is JSON: the app, and one mistake, such as {"prints": "Run", "instead_of": "Walk"}. The app's code is not changed, so
this works however the app is written, as long as its tests run commands through `main()` in `<app>/__main__.py`.
"""

import contextlib
import importlib
import io
import json
import os
import sys

sys.path.insert(0, os.getcwd())
APP, MISTAKE = json.loads(os.environ["MISTAKE"])
module = importlib.import_module(f"{APP}.__main__")
right = module.main


def wrong(argv=None):
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            return right(argv)
    finally:
        sys.stdout.write(printed.getvalue().replace(MISTAKE["instead_of"], MISTAKE["prints"]))


module.main = wrong
