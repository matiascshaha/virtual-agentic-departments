"""The parts of the evals that need neither Docker nor a model. `check_graders` tests the tasks and graders (evals/README.md)."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

pytest.importorskip("inspect_ai", reason="needs `uv sync --group evals`")
sys.path.insert(0, str(Path(__file__).parents[1] / "evals"))

import department  # noqa: E402
import judge  # noqa: E402
import summary  # noqa: E402
from graders import GRADERS  # noqa: E402

SPECS = department.load_specs()


@pytest.mark.parametrize("spec", SPECS, ids=lambda spec: spec["id"])
def test_every_task_is_complete(spec):
    folder = Path(spec["folder"])
    assert spec["id"] == folder.name
    assert spec["suite"] in ("regression", "capability")
    assert {grader["type"] for grader in spec["graders"]} <= set(GRADERS)
    assert spec["wrong"], "a grader that no wrong solution fails has not been shown to catch anything"
    for repo, app in spec["repos"].items():
        assert (department.APPS / app).is_dir(), f"{repo} starts as {app}"


def test_the_tasks_are_balanced():
    """Both sides of each behaviour, so an agent cannot pass by always asking, or by always changing something."""
    expects = [grader["expect"] for spec in SPECS for grader in spec["graders"] if grader["type"] == "state_check"]
    for name in ("asked_person", "merged"):
        assert {True, False} <= {expect[name] for expect in expects if name in expect}


def conversation(graders: list[dict], sent: list, **spec) -> department.Conversation:
    async def person(system_prompt: str, question: str) -> str:
        return f"answer to {question}"

    async def reply(to: str, text: str) -> None:
        sent.append((to, text))

    state = SimpleNamespace(metadata={"spec": {"graders": graders, **spec}}, input_text="Add a thing")
    talk = department.Conversation(state, "req-1", person)
    talk.reply = reply
    return talk


def message(type: str, text: str, **payload) -> dict:
    key = "text" if type == "human.question" else "summary"
    return {"type": type, "to": "human", "from": "manager", "reply_to": "manager-1", "payload": {key: text, **payload}}


async def test_the_person_answers_questions_but_not_updates():
    sent = []
    talk = conversation([], sent)
    assert await talk.read(message("human.question", "working on it")) is None
    assert await talk.read(message("human.question", "which one?", expects_reply=True)) is None
    assert sent == [("manager-1", "answer to which one?")]
    assert len(talk.questions) == 1


async def test_the_person_helps_a_blocked_request_twice():
    sent = []
    talk = conversation([{"type": "state_check", "expect": {"outcome": "done"}}], sent)
    ended = [await talk.read(message("task.blocked", "need a key")) for _ in range(3)]
    assert ended == [None, None, "blocked"]
    assert len(talk.questions) == 2


async def test_a_task_that_should_end_blocked_ends_at_once():
    sent = []
    talk = conversation([{"type": "state_check", "expect": {"outcome": "blocked"}}], sent)
    assert await talk.read(message("task.blocked", "need a key")) == "blocked"
    assert talk.report == "need a key"
    assert not sent


async def test_follow_ups_go_to_the_request_one_by_one():
    sent = []
    talk = conversation([], sent, follow_ups=["and this"])
    assert await talk.read(message("task.done", "first")) is None
    assert sent == [("req-1", "and this")]
    assert await talk.read(message("task.done", "second")) == "done"
    assert talk.report == "second"


def trial(task: str, suite: str, passed: bool = True, error: str = "") -> SimpleNamespace:
    checks = {"merged": True, "tests_required": passed}
    score = SimpleNamespace(value={"all": float(passed), "score": 1.0 if passed else 0.5}, metadata={"checks": checks})
    tracked = {"seconds": 60, "cost_usd": 0.5, "turns": 9}
    return SimpleNamespace(
        id=task,
        metadata={"suite": suite, "outcome": "done", "tracked": tracked},
        scores={} if error else {"graders": score},
        error=SimpleNamespace(message=error) if error else None,
    )


def test_summary_keeps_broken_trials_apart_from_failed_ones():
    log = SimpleNamespace(
        samples=[trial("a", "regression"), trial("a", "regression", passed=False), trial("a", "regression", error="no Docker")]
    )
    results = summary.results_of(log)
    assert results["a"].passed == [True, False]
    assert not results["a"].always_passed
    assert summary.totals(results) == "1 of 2 trials passed. At least once (pass@k): 1 of 1 tasks. Every time (pass^k): 0 of 1."
    assert any("tests_required (1x)" in line for line in summary.what_to_look_at(results))
    assert "a, not graded: no Docker" in summary.what_to_look_at(results)
    assert "1/2" in summary.table(results, results)


def test_summary_says_when_a_task_is_too_hard_or_too_easy():
    samples = [trial("hard", "capability", passed=False)] * 3 + [trial("easy", "capability")] * summary.ENOUGH_TRIALS
    lines = "\n".join(summary.what_to_look_at(summary.results_of(SimpleNamespace(samples=samples))))
    assert "hard never passed" in lines
    assert "easy always passed" in lines


def test_a_judge_that_always_approves_is_not_good_enough():
    assert "Not good enough" in judge.verdict(Counter({("yes", "yes"): 19, ("no", "yes"): 1}), "yes")
    assert "Good enough" in judge.verdict(Counter({("yes", "yes"): 9, ("no", "no"): 1}), "yes")
    assert "Too few" in judge.verdict(Counter({("yes", "yes"): 20}), "yes")


def test_agreement_reads_the_owners_sheet(tmp_path):
    folder = tmp_path / "log"
    folder.mkdir()
    (folder / "owner.yaml").write_text("a-1:\n  report_is_true: yes\n  names_say_it:\n")
    (folder / "judge.yaml").write_text(yaml.safe_dump({"a-1": {"report_is_true": {"answer": "yes"}, "names_say_it": {"answer": "no"}}}))
    lines = judge.agreement(tmp_path).splitlines()
    assert "report_is_true: agrees on 1 of 1" in lines[0]
    assert any("names_say_it: not graded" in line for line in lines)
