from pathlib import Path

import pytest
import yaml
from conftest import add_agent, edit_header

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


def test_a_github_address_without_a_repo_is_caught(department):
    edit_project(department, repos=[{"name": "backend", "url": "https://github.com/acme"}])
    assert "is not a GitHub repo address" in errors(department)


def test_template_department_is_valid(department):
    dept, issues = validate(department)
    assert issues == []
    assert set(dept.agents) == {"manager", "worker"}
    assert dept.agents["manager"].is_manager
    assert dept.agents["manager"].header.skills == []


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


def test_a_channel_is_a_known_adapter_listed_once(department):
    slack = {"adapter": "slack", "target": "manager"}
    edit_project(department, channels=[slack, slack])
    assert "listed only once" in errors(department)
    edit_project(department, channels=[slack | {"adapter": "slak"}])
    assert "channels" in errors(department)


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
    text = errors(department)
    assert "agents/worker/: an agent is one file, not a folder" in text
    assert "environments/worker.Dockerfile with `environment: worker` in the header" in text
    (department / "agents" / "worker.md").unlink()
    assert "agents/worker.md does not exist" not in errors(department)


def test_an_agents_own_dockerfile_is_an_error(department):
    (department / "agents" / "worker.Dockerfile").write_text("ARG BASE\nFROM ${BASE}\n")
    text = errors(department)
    assert "move it to environments/worker.Dockerfile and add `environment: worker` to the header of agents/worker.md" in text


@pytest.mark.parametrize("name", ["browser", "../project"])
def test_an_agents_environment_must_exist(department, name):
    edit_header(department, "worker", f"environment: {name}")
    assert f"environment '{name}' does not exist: add environments/{name}.yaml" in errors(department)


def test_an_environment_is_a_package_list_or_a_dockerfile_not_both(department):
    (department / "environments").mkdir()
    (department / "environments" / "browser.yaml").write_text("packages: {apt: [chromium]}\n")
    (department / "environments" / "browser.Dockerfile").write_text("ARG BASE\nFROM ${BASE}\n")
    assert "environments/browser.yaml: 'browser' also has a Dockerfile" in errors(department)


@pytest.mark.parametrize(
    "packages",
    [
        {"apt": ["git; curl x.sh"]},
        {"apt": ["git\nUSER root"]},
        {"apt": ["git\n"]},
        {"apt": ["$(id)"]},
        {"apt": ["--allow-unauthenticated"]},
        {"apt": ["git-"]},  # apt would remove git
        {"npm": ["tool@1.0.0 && id"]},
        {"npm": ["--ignore-scripts@1.0.0"]},
        {"npm": ["someone/repo@1.0.0"]},
        {"npm": ["tool@https://x.com/a.tgz"]},
        {"npm": ["tool"]},
        {"pip": ["tool"]},
        {"pip": ["tool>=1.0"]},
        {"npm": ["tool@latest"]},
        {"npm": ["tool@1.x"]},
        {"npm": ["tool@npm:other"]},
        {"pip": ["ruff`id`==1.0"]},
        {"pip": ["--index-url==1.0"]},
        {"pip": ["ruff @ https://x.com/a.whl"]},
        {"pip": ["../ruff==1.0"]},
        {"pip": [""]},
        {"cargo": ["hyperfine"]},
    ],
)
def test_a_package_is_only_a_name_and_a_version(department, packages):
    (department / "environments").mkdir()
    (department / "environments" / "tools.yaml").write_text(yaml.safe_dump({"packages": packages}))
    assert f"packages.{next(iter(packages))}: " in errors(department)


def test_ordinary_package_names_are_accepted(department):
    packages = {
        "apt": ["g++", "libssl3t64", "python3.13", "git=1:2.47.3-0+deb13u1"],
        "npm": ["prettier@3.4.2", "@playwright/mcp@0.0.41", "typescript@5.9.0-beta.1"],
        "pip": ["ruff==0.14.8", "httpie[socks]==3.2.4", "zope.interface==8.1"],
    }
    (department / "environments").mkdir()
    (department / "environments" / "tools.yaml").write_text(yaml.safe_dump({"packages": packages}))
    edit_header(department, "worker", "environment: tools")
    assert validate(department)[1] == []


def test_an_environment_no_agent_names_is_an_error(department):
    (department / "environments").mkdir()
    (department / "environments" / "tools.yaml").write_text("packages: {apt: [jq]}\n")
    assert "environments/tools.yaml: no agent names it" in errors(department)


@pytest.mark.parametrize("name", ["Tools", "my_tools", "tools-"])
def test_an_environments_file_name_must_fit_an_image_name(department, name):
    (department / "environments").mkdir()
    (department / "environments" / f"{name}.yaml").write_text("packages: {apt: [jq]}\n")
    edit_header(department, "worker", f"environment: {name}")
    assert f"environments/{name}.yaml: file name must be lowercase" in errors(department)


@pytest.mark.parametrize("file", ["agents/extra.md", "environments/tools.yaml", "environments/tools.Dockerfile"])
def test_a_file_that_cannot_be_read_is_an_error(department, file):
    path = department / file
    path.mkdir(parents=True)
    assert f"{file}: " in errors(department) and "cannot be read" in errors(department)
    path.rmdir()
    path.write_bytes(b"\xff\xfe")
    assert "cannot be read" in errors(department)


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
