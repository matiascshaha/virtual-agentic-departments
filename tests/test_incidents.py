from collections import Counter
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from vdept.cli import app
from vdept.review import incidents
from vdept.review.incidents import Incident, caused_by, change_commits, form_fields, incident, issue_address, pull_number
from vdept.review.pull_request_statistics import PullStatistics, statistics_text

FORM = """### Caused by

#42

### Fixed by

_No response_

### What broke

The image tag ignores the commons commit,
so clusters keep old plugins.

### Which layer should have caught it

The reviewer"""


def an_issue(number: int = 7, body: str = FORM, title: str = "Incident: Image tag ignores the commons") -> dict:
    return {"number": number, "title": title, "html_url": f"https://github.com/acme/api/issues/{number}", "body": body}


def test_an_incident_is_read_from_the_issue_form():
    found = incident("acme/api", an_issue())
    assert (found.caused_by, found.fixed_by, found.layer) == (42, "", "The reviewer")
    assert found.what_broke == "The image tag ignores the commons commit,\nso clusters keep old plugins."
    assert form_fields("") == {} and incident("acme/api", an_issue(body="")).layer == "Not sure"


@pytest.mark.parametrize(
    "text, number", [("#42", 42), ("42", 42), ("https://github.com/acme/api/pull/42", 42), ("a1b2c3d", None), ("", None)]
)
def test_pull_numbers(text, number):
    assert pull_number(text) == number


def test_issue_addresses():
    assert issue_address("https://github.com/acme/api/issues/7") == ("acme/api", 7)
    assert issue_address("acme/api#7") == ("acme/api", 7)
    with pytest.raises(ValueError):
        issue_address("issue 7")


def commit(sha: str, parents: list[str], message: str = "Change") -> dict:
    return {"sha": sha, "parents": [{"sha": parent} for parent in parents], "commit": {"message": message}}


@pytest.mark.parametrize(
    "landed, commits, history, base",
    [
        (commit("m", ["main", "branch"], "Merge pull request #42"), 3, [], "main"),
        (commit("s", ["main"], "Fix the tag (#42)\n\nDetails"), 3, [], "main"),
        (commit("c", ["main"]), 1, [], "main"),
        (commit("c3", ["c2"]), 3, [commit("c2", ["c1"]), commit("c1", ["main"]), commit("main", ["old"])], "main"),
    ],
    ids=["merge", "squash", "one-commit rebase", "rebase"],
)
def test_the_change_is_found_however_it_was_merged(landed, commits, history, base):
    assert change_commits({"number": 42, "commits": commits}, [landed, *history]) == (base, landed["sha"])


def test_the_report_counts_incidents_from_the_merged_pull_requests_only():
    found = [incident("acme/api", an_issue(1)), incident("acme/api", an_issue(2, FORM.replace("#42", "#9")))]
    statistics = PullStatistics(pulls=4, approvals=[1, 1, 1, 1], incidents=caused_by(found, {42, 43}))
    text = statistics_text("acme/api", statistics, Counter())
    assert "Incidents          1 (25%), from issues labelled incident. Should have been caught by: The reviewer 1" in text


@pytest.fixture
def on_github(monkeypatch):
    pulls = {
        42: {"number": 42, "commits": 1, "merged_at": "2026-12-01", "merge_commit_sha": "abc123"},
        45: {"number": 45, "commits": 1, "merged_at": "2026-12-02", "merge_commit_sha": "def456"},
        50: {"number": 50, "commits": 1, "merged_at": None, "merge_commit_sha": "0dd"},
    }

    async def read_issue(repo, number):
        return an_issue(number, FORM.replace("_No response_", "#45"))

    async def read_pull_fields(repo, number):
        return pulls[number]

    async def read_history(repo, sha, count):
        return [commit(sha, ["before"])]

    for name, fake in {"read_issue": read_issue, "read_pull_fields": read_pull_fields, "read_history": read_history}.items():
        monkeypatch.setattr(incidents, name, fake)


async def test_an_incident_becomes_an_unconfirmed_eval_case(on_github):
    case = await incidents.case_from_issue("acme/api#7")
    assert case == {
        "id": "image-tag-ignores-the-commons",
        "repo": "acme/api",
        "base": "before",
        "head": "abc123",
        "fixed_by": "def456",
        "incident": "https://github.com/acme/api/issues/7",
        "confirmed": False,
        "bug": "The image tag ignores the commons commit,\nso clusters keep old plugins.",
    }


async def test_an_incident_needs_a_merged_cause(on_github):
    unmerged = Incident("acme/api", 8, "t", "u", 50, "", "broke", "Not sure")
    with pytest.raises(ValueError, match="never merged"):
        await incidents.eval_case(unmerged)
    with pytest.raises(ValueError, match="Caused by"):
        await incidents.eval_case(Incident("acme/api", 9, "t", "u", None, "", "broke", "Not sure"))


def test_the_case_command_writes_a_case_the_eval_reads(on_github, tmp_path: Path):
    result = CliRunner().invoke(app, ["review-case", "acme/api#7", "--cases", str(tmp_path)])
    assert result.exit_code == 0, result.output
    written = yaml.safe_load((tmp_path / "image-tag-ignores-the-commons.yaml").read_text())
    assert written["incident"] == "https://github.com/acme/api/issues/7" and written["confirmed"] is False
    again = CliRunner().invoke(app, ["review-case", "acme/api#7", "--cases", str(tmp_path)])
    assert again.exit_code != 0 and "already exists" in again.output
