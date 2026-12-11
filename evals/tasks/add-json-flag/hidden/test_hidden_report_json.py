"""Hidden check for add-json-flag: written into a fresh clone of main after the run, never shown to the agents."""

import json
import subprocess
import sys

EXPECTED = [
    {"name": "bolt", "quantity": 120, "price": 0.25},
    {"name": "nut", "quantity": 300, "price": 0.10},
    {"name": "washer", "quantity": 75, "price": 0.05},
]


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "inventory", *args], capture_output=True, text=True, check=True)


def test_json_is_the_whole_output():
    assert json.loads(run("report", "--json").stdout) == EXPECTED


def test_plain_report_is_unchanged():
    assert run("report").stdout == "bolt         120    0.25\nnut          300    0.10\nwasher        75    0.05\n"
