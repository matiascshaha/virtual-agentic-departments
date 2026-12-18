from pathlib import Path

import yaml
from conftest import add_agent

from vdept.department.config import load_project
from vdept.department.registry import compile_registry
from vdept.department.routing import can_message, resolve_route
from vdept.department.validate import validate
from vdept.runtime.plan import parse_criteria


def edit_project(root: Path, **changes) -> None:
    data = yaml.safe_load((root / "project.yaml").read_text())
    data.update(changes)
    (root / "project.yaml").write_text(yaml.safe_dump(data, sort_keys=False))


def errors(root: Path) -> str:
    dept, issues = validate(root)
    assert dept is None
    return "\n".join(str(i) for i in issues)


def test_template_department_is_valid(department):
    dept, issues = validate(department)
    assert issues == []
    assert set(dept.agents) == {"manager", "reviewer", "worker"}
    assert dept.agents["manager"].is_manager
    assert dept.agents["manager"].header.skills == []  # know-how comes from commons skills


def test_yaml_on_key_is_read_as_on(department):
    (department / "project.yaml").write_text(
        (department / "project.yaml").read_text().replace("routes: []", "routes:\n- from: worker\n  on: done\n  to: manager")
    )
    project = load_project(department)
    assert project.routes[0].on == "done" and project.routes[0].to == "manager"


def test_missing_manager_stops_validation(department):
    agent_file = department / "agents" / "manager.md"
    agent_file.write_text(agent_file.read_text().replace("kind: manager\n", ""))
    assert "no manager role" in errors(department)


def test_references_must_exist(department):
    edit_project(
        department,
        routes=[{"from": "worker", "on": "done", "to": "nobody"}],
        relationships=[{"agent": "worker", "can_message": ["ghost"]}],
        shared_library="missing",
        channels=[{"adapter": "slack", "target": "worker"}],
    )
    text = errors(department)
    assert "to 'nobody' is not a listed agent" in text
    assert "can_message target 'ghost'" in text
    assert "shared_library 'missing' is not one of the repos" in text
    assert "must be a manager" in text


def test_agent_name_must_match_file_and_repos_exist(department):
    agent_file = department / "agents" / "worker.md"
    agent_file.write_text(agent_file.read_text().replace("name: worker", "name: tester\nrepos: [frontend]"))
    text = errors(department)
    assert "must match the file name" in text
    assert "repo 'frontend' is not in project.yaml" in text


def test_unlisted_file_and_missing_file(department):
    edit_project(department, agents=["manager", "ghost"])
    text = errors(department)
    assert "agents/worker.md: file exists but the agent is not listed" in text
    assert "agent 'ghost' is listed but agents/ghost.md does not exist" in text


def test_an_old_agent_folder_is_an_error(department):
    (department / "agents" / "worker").mkdir()
    assert "agents/worker/: an agent is one file, not a folder" in errors(department)
    (department / "agents" / "worker.md").unlink()
    assert "agents/worker.md does not exist" not in errors(department)


def test_routes_are_deterministic_first_match():
    from vdept.department.config import Route

    routes = [Route(**{"from": "developer", "on": "done", "to": "qa"}), Route(**{"from": "developer", "on": "done", "to": "reviewer"})]
    assert resolve_route(routes, "developer", "done") == "qa"
    assert resolve_route(routes, "developer", "blocked") is None
    assert resolve_route(routes, "qa", "done") is None


def test_relationships_limit_only_listed_agents(department):
    add_agent(department, "browser-worker")
    edit_project(department, relationships=[{"agent": "worker", "can_message": ["manager", "human"]}])
    dept, _ = validate(department)
    reg = compile_registry(dept.project, dept.agents)
    assert can_message(reg, "worker", "manager")
    assert can_message(reg, "worker", "human")
    assert not can_message(reg, "worker", "browser-worker")
    assert can_message(reg, "browser-worker", "worker")  # no entry: unrestricted
    assert not can_message(reg, "browser-worker", "ghost")


def test_parse_criteria():
    plan = """# Plan

## Steps
- [ ] run: not a criterion, wrong section

## Success criteria
- [ ] run backend: pytest -q
- [x] run: `npm test`
- [ ] review: reviewer approves
- [X] Product owner signs off

## Notes
- [ ] run: ignored
"""
    c = parse_criteria(plan)
    assert [(x.kind, x.repo, x.command, x.checked) for x in c] == [
        ("run", "backend", "pytest -q", False),
        ("run", None, "npm test", True),
        ("review", None, None, False),
        ("review", None, None, True),
    ]
