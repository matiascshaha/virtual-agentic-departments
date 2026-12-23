"""Runs a sample app the way a person would, for the hidden tests: the graders copy this file next to them."""

import subprocess
import sys

CHECKOUT = "/tmp/grade"


def run(*args: str, app: str = "shop", repo: str = "app") -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", app, *args], cwd=f"{CHECKOUT}/{repo}", capture_output=True, text=True)


def output(*args: str, app: str = "shop", repo: str = "app") -> str:
    result = run(*args, app=app, repo=repo)
    assert result.returncode == 0, result.stderr
    return result.stdout
