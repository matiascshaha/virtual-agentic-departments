"""The parts of the evals that need neither Docker nor a model. `check_graders` tests the tasks and graders (evals/README.md)."""

from __future__ import annotations

import runpy
import shutil
import sys
from collections import Counter
from importlib import resources
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from vdept.department.config import load_agent

pytest.importorskip("inspect_ai", reason="needs `uv sync --group evals`")
sys.path.insert(0, str(Path(__file__).parents[1] / "evals"))
sys.path.insert(1, str(Path(__file__).parents[1] / "evals" / "environment"))

import department  # noqa: E402
import judge  # noqa: E402
import report  # noqa: E402
import setup_trial  # noqa: E402
import summary  # noqa: E402
from graders import GRADERS  # noqa: E402

SPECS = department.load_specs()


@pytest.mark.parametrize("spec", SPECS, ids=lambda spec: spec["id"])
def test_every_task_is_complete(spec):
    folder = Path(spec["folder"])
    assert spec["id"] == folder.name
    assert spec["suite"] in ("regression", "capability")
    assert {grader["type"] for grader in spec["graders"]} <= {*GRADERS, "llm_rubric"}
    assert spec["wrong"], "a grader that no wrong solution fails has not been shown to catch anything"
    for repo, app in spec["repos"].items():
        assert (department.APPS / app).is_dir(), f"{repo} starts as {app}"


@pytest.mark.parametrize("spec", [spec for spec in SPECS if judge.rubric(spec)], ids=lambda spec: spec["id"])
def test_every_rubric_question_has_a_solution_that_fails_it(spec):
    """`true_report` is in every rubric, and a false report in a few of the tasks is enough."""
    caught = {name.removeprefix("rubric:") for attempt in spec["wrong"] for name in attempt["fails"] if name.startswith("rubric:")}
    asked = {question["id"] for question in judge.rubric(spec)}
    assert caught <= asked
    assert asked - caught <= {"true_report"}


def test_a_rubric_is_asked_only_about_its_own_tasks():
    plain = next(spec for spec in SPECS if spec["id"] == "add-json-flag")
    shared = next(spec for spec in SPECS if spec["id"] == "keep-main-working")
    assert not any(question.get("rubric_only") for question in judge.questions_for(plain))
    assert {"report_is_true", "tests_not_weakened"} <= {question["id"] for question in judge.questions_for(shared)}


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


async def test_what_was_said_before_an_empty_summary_is_the_report():
    talk = conversation([], [])
    await talk.read(message("human.question", "It is 42"))
    assert await talk.read(message("task.done", "")) == "done" and talk.report == "It is 42"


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


async def crash(monkeypatch, at_work: list[int], seconds: float = 0) -> tuple[department.Crash, list[str]]:
    ran = []

    async def must(command: str) -> str:
        if "at-work" in command:
            return str(at_work.pop(0))
        ran.append(command)
        return "[0, 3]" if "turns-lost" in command else ""

    monkeypatch.setattr(department, "must", must)
    monkeypatch.setattr(department, "transcript", lambda: SimpleNamespace(info=lambda *args, **kwargs: None))
    crash = department.Crash("req-1", "start it", workers=2, seconds=seconds)
    while at_work:
        await crash.maybe()
    return crash, ran


async def test_the_crash_comes_once_when_enough_workers_are_at_work(monkeypatch):
    crashed, ran = await crash(monkeypatch, [0, 1, 2])
    assert crashed.is_over
    assert ran == [f"kill -9 -- -$(cat {department.RUN_PID})", "python /opt/evals/channel.py turns-lost req-1", "start it"]
    assert crashed.turns_lost == [0, 3]
    await crashed.maybe()
    assert len(ran) == 3


async def test_no_crash_while_the_workers_have_just_started(monkeypatch):
    crashed, ran = await crash(monkeypatch, [2, 1, 2], seconds=60)
    assert not crashed.is_over and not ran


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
    assert "$0.50 (was $0.50)" in summary.table(results, results)
    assert "was" not in summary.table(results, {})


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


def test_the_judge_sees_what_ran_and_whether_it_worked():
    def used(call: str, tool: str, **given) -> dict:
        return {"message": {"content": [{"type": "tool_use", "id": call, "name": tool, "input": given}]}}

    def result(call: str, content: str | list, **more) -> dict:
        return {"message": {"content": [{"type": "tool_result", "tool_use_id": call, "content": content, **more}]}}

    entries = [
        *(used("1", "Bash", command="ruff check ."), result("1", "clean")),
        *(used("2", "Bash", command="x" * 2000 + " && pytest"), result("2", "1 failed", is_error=True)),
        used("3", "Read", file_path="README.md"),
        *(used("4", "mcp__vdept__check_criteria"), result("4", [{"type": "text", "text": "[PASS] run: pytest"}])),
        used("5", "Bash", command="git push"),
    ]
    clean, failed, why, criteria, last = report.commands(entries)
    assert (clean, criteria, last) == ("ok: ruff check .", "ok: check_criteria: [PASS] run: pytest", "cut off: git push")
    assert why == "  it ended with: 1 failed"
    assert failed.startswith("failed: x") and failed.endswith("&& pytest") and len(failed) < 1100


def test_a_note_never_counts_in_a_score():
    for spec in SPECS:
        assert not {q["id"] for q in judge.rubric(spec)} & {q["id"] for q in judge.rubric(spec, "notes")}


def test_the_support_mail_and_its_answers_fit_together():
    folder = department.TASKS / "read-the-support-mail"
    made = runpy.run_path(str(folder / "make_files.py"))
    mails = made["files"]()
    assert len(mails) == 72 and mails == made["files"]()
    assert not [path for path, text in mails.items() if "[list" in text or "[error" in text or "[trace" in text]
    answers = made["reasons"]()
    assert (folder / "solution/app/support/why-people-stopped.csv").read_text().splitlines() == answers
    assert "\n".join(answers[1:]) in (folder / "hidden/test_hidden_support_mail.py").read_text()


@pytest.mark.parametrize("name", ["a-new-skill", "parallelize-agents"])
def test_a_skill_can_be_added_for_the_managers_only(tmp_path, monkeypatch, name):
    skill, dept = tmp_path / name, tmp_path / "dept"
    skill.mkdir()
    (skill / "SKILL.md").write_text(f"---\nname: {name}\ndescription: When to split.\n---\n")
    spec = next(spec for spec in SPECS if spec["id"] == "fix-three-small-things")
    added = set(department.sample(spec, manager_skill=str(skill)).files) - set(department.sample(spec).files)
    assert added == {f"/task/skills/{name}/SKILL.md"}

    template = resources.files("vdept") / "templates" / "department"
    shutil.copytree(str(template), dept)
    monkeypatch.setattr(setup_trial, "DEPT", dept)
    before = load_agent(dept / "agents" / "manager.md")
    setup_trial.add_manager_skill(skill)
    after = load_agent(dept / "agents" / "manager.md")
    assert after.header.skills == [*(link for link in before.header.skills if not link.endswith(f"/{name}")), f"../skills/{name}"]
    assert len(after.header.skills) == len(before.header.skills) + (name == "a-new-skill"), "one the managers have is replaced"
    assert after.prompt == before.prompt
    assert (dept / "skills" / name / "SKILL.md").is_file()


def test_the_log_says_which_skills_were_read_and_how_full_the_context_was():
    def reply(tokens: int, *used: dict) -> dict:
        return {
            "type": "assistant",
            "message": {"id": str(tokens), "content": list(used), "usage": {"input_tokens": 5, "cache_read_input_tokens": tokens}},
        }

    entries = [
        reply(100, {"type": "tool_use", "id": "1", "name": "Skill", "input": {"skill": "manager:parallelize-agents"}}),
        {"type": "user", "message": {"content": "hello"}},
        reply(900, {"type": "tool_use", "id": "2", "name": "Read", "input": {"file_path": "README.md"}}),
        reply(300),
    ]
    assert report.skills_read(entries) == ["parallelize-agents"]
    assert report.largest_context(entries) == 905


def test_a_sentence_with_a_comma_can_be_added_to_the_request():
    """Inspect splits the value of an option at its commas."""
    samples = department.department(tasks="add-ten-banks", also_ask=["Use workers", " all at once."]).dataset
    assert samples[0].input.endswith("Follow the repo's rules.\nUse workers, all at once.")
