"""Validation before shipping (R26).

Checks every agent file, unique names, that every reference exists (routes,
relationships, channel, schedule, event and backlog targets, repos, environments) and that the department has a manager role.
Any error stops build, deploy and run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from ..github import github_name, is_in
from .config import (
    NAME_RE,
    NAME_RULE,
    OFTEN,
    AgentSpec,
    Backlog,
    ConfigError,
    Project,
    Schedule,
    WorkEvent,
    load_agent,
    load_environment,
    load_project,
)
from .environments import ENVIRONMENTS_DIR, Environment
from .mcp_servers import OWN_SERVER
from .routing import HUMAN

MAX_SCHEDULE_NAMES = 42  # Kubernetes allows 52 for a CronJob, and `-schedule-` goes between them
SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")


@dataclass
class Issue:
    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.where}: {self.message}"


@dataclass
class Department:
    root: Path
    project: Project
    agents: dict[str, AgentSpec]
    environments: dict[str, Environment]


def _load_environments(files: list[Path], issues: list[Issue]) -> dict[str, Environment]:
    environments: dict[str, Environment] = {}
    for file in files:
        where = f"{ENVIRONMENTS_DIR}/{file.name}"
        if not NAME_RE.match(file.stem):
            issues.append(Issue(where, f"file name {NAME_RULE} (it is the environment name)"))
        if file.stem in environments:
            issues.append(Issue(where, f"{file.stem!r} also has a Dockerfile: keep only one of the two"))
        try:
            environments[file.stem] = load_environment(file)
        except ConfigError as e:
            issues.append(Issue(where, str(e)))
    return environments


def _schedule_problems(schedule: Schedule, project: Project, agents: dict[str, AgentSpec]) -> list[str]:
    problems = []
    if not NAME_RE.match(schedule.name):
        problems.append(f"name {schedule.name!r} {NAME_RULE}")
    if schedule.name == OFTEN:
        problems.append(f"the name {OFTEN!r} is taken: the chart uses it for the CronJob that runs every 5 minutes")
    if len(project.project) + len(schedule.name) > MAX_SCHEDULE_NAMES:
        problems.append(f"its name and the project's are together longer than {MAX_SCHEDULE_NAMES} characters, too long for a CronJob")
    return problems + _time_zone_problems(schedule.time_zone) + _start_problems(schedule, project, agents)


def _backlog_problems(backlog: Backlog, project: Project, agents: dict[str, AgentSpec]) -> list[str]:
    problems = [] if project.daily_limit else ["needs a daily_limit, because goals start while nobody is watching (R62)"]
    return problems + _start_problems(backlog, project, agents)


def _time_zone_problems(time_zone: str) -> list[str]:
    try:
        ZoneInfo(time_zone)
    except (OSError, ValueError, LookupError):
        return [f"time_zone {time_zone!r} is not a time zone such as America/New_York"]
    return []


def _event_problems(event: WorkEvent, project: Project, agents: dict[str, AgentSpec]) -> list[str]:
    problems = _start_problems(event, project, agents)
    if project.github_org:
        if not project.daily_limit:
            problems.append("needs a daily_limit with github_org, because checks can fail in many repos at once (R62)")
    elif not any(github_name(repo.url) for repo in project.repos if repo.name != project.context_repo):
        problems.append(f"{event.when} needs a repo on GitHub")
    return problems


def _start_problems(item: Schedule | WorkEvent | Backlog, project: Project, agents: dict[str, AgentSpec]) -> list[str]:
    problems, target = [], agents.get(item.target)
    if item.target not in project.agents:
        problems.append(f"target {item.target!r} is not a listed agent")
    elif target and not target.is_manager:
        problems.append(f"target {item.target!r} must be a manager")
    if item.slack_channel and not any(channel.adapter == "slack" for channel in project.channels):
        problems.append("slack_channel needs the slack adapter under channels")
    return problems


def validate(root: Path) -> tuple[Department | None, list[Issue]]:
    issues: list[Issue] = []
    try:
        project = load_project(root)
    except ConfigError as e:
        return None, [Issue("project.yaml", str(e))]

    if not NAME_RE.match(project.project):
        issues.append(Issue("project.yaml", f"project name {project.project!r} {NAME_RULE}"))

    agents_dir = root / "agents"
    files = sorted(agents_dir.glob("*.md")) if agents_dir.is_dir() else []
    agents: dict[str, AgentSpec] = {}
    for file in files:
        where = f"agents/{file.name}"
        if not NAME_RE.match(file.stem):
            issues.append(Issue(where, f"file name {NAME_RULE} (it is the agent name)"))
        try:
            spec = load_agent(file)
        except ConfigError as e:
            issues.append(Issue(where, str(e)))
            continue
        if spec.header.name != file.stem:
            issues.append(Issue(where, f"name {spec.header.name!r} must match the file name {file.stem!r}"))
        agents[file.stem] = spec

    listed = set(project.agents)
    for name in project.agents:
        if (agents_dir / name).is_dir():
            move = (
                f"move its text to agents/{name}.md, and any Dockerfile to environments/{name}.Dockerfile "
                f"with `environment: {name}` in the header of agents/{name}.md, then delete the folder"
            )
            issues.append(Issue(f"agents/{name}/", f"an agent is one file, not a folder: {move}"))
        elif name not in agents and not (agents_dir / f"{name}.md").is_file():
            issues.append(Issue("project.yaml", f"agent {name!r} is listed but agents/{name}.md does not exist"))
    if len(listed) != len(project.agents):
        issues.append(Issue("project.yaml", "agents list has duplicates"))
    for name in agents:
        if name not in listed:
            issues.append(Issue(f"agents/{name}.md", "file exists but the agent is not listed in project.yaml"))

    for file in sorted(agents_dir.glob("*.Dockerfile")):
        move = f"move it to environments/{file.name} and add `environment: {file.stem}` to the header of agents/{file.stem}.md"
        issues.append(Issue(f"agents/{file.name}", f"a Dockerfile belongs to an environment, not to an agent: {move}"))

    active = {n: a for n, a in agents.items() if n in listed}
    managers = [n for n, a in active.items() if a.is_manager]
    if not managers:
        issues.append(Issue("project.yaml", "the department has no manager role (an agent with kind: manager is required)"))

    reviewers = [n for n, a in active.items() if a.is_reviewer]
    if len(reviewers) > 1:
        issues.append(Issue("project.yaml", f"only one agent can have kind: reviewer, not {', '.join(reviewers)}"))
    if reviewers and project.pull_reviews.app_id is None:
        issues.append(
            Issue(
                "project.yaml", "the reviewer needs the ID of its own GitHub App, as app_id under pull_reviews: VD knows its checks by it"
            )
        )
    for name in reviewers:
        if name in {end for rule in project.routes for end in (rule.from_, rule.to)} | {
            end for rel in project.relationships or [] for end in (rel.agent, *rel.can_message)
        }:
            issues.append(
                Issue("project.yaml", f"{name!r} is the reviewer: it finds its work on GitHub, so routes and relationships cannot name it")
            )
        given = agents[name].header
        if given.always_on is False:
            issues.append(Issue(f"agents/{name}.md", "the reviewer cannot scale to zero: nothing would look at GitHub then"))
        if unused := [key for key in ("repos", "skills", "mcp_servers", "web") if getattr(given, key)]:
            issues.append(
                Issue(
                    f"agents/{name}.md", f"the reviewer does not use {', '.join(unused)}: it reads the pull request's repo and nothing else"
                )
            )

    for repo in project.repos:
        if "github.com" in repo.url.lower() and github_name(repo.url) is None:
            issues.append(Issue("project.yaml", f"{repo.url!r} is not a GitHub repo address such as github.com/owner/name"))
        elif project.github_org and (on_github := github_name(repo.url)) and not is_in(project.github_org, on_github):
            issues.append(Issue("project.yaml", f"{repo.url!r} is not in github_org {project.github_org!r}, the only one VD may work in"))

    repo_names = [r.name for r in project.repos]
    if len(set(repo_names)) != len(repo_names):
        issues.append(Issue("project.yaml", "repos have duplicate names"))
    for field_name in ("shared_library", "context_repo"):
        value = getattr(project, field_name)
        if value and value not in repo_names and not project.github_org:  # with github_org, GitHub says so when the agents run
            issues.append(Issue("project.yaml", f"{field_name} {value!r} is not one of the repos"))

    for i, rule in enumerate(project.routes):
        for end, value in (("from", rule.from_), ("to", rule.to)):
            if value not in listed:
                issues.append(Issue(f"project.yaml routes[{i}]", f"{end} {value!r} is not a listed agent"))

    for i, rel in enumerate(project.relationships or []):
        if rel.agent not in listed:
            issues.append(Issue(f"project.yaml relationships[{i}]", f"agent {rel.agent!r} is not a listed agent"))
        for target in rel.can_message:
            if target != HUMAN and target not in listed:
                issues.append(Issue(f"project.yaml relationships[{i}]", f"can_message target {target!r} is not a listed agent"))

    if len({channel.adapter for channel in project.channels}) != len(project.channels):
        issues.append(Issue("project.yaml channels", "an adapter can be listed only once: it connects one workspace to one manager"))
    for i, channel in enumerate(project.channels):
        if channel.target not in listed:
            issues.append(Issue(f"project.yaml channels[{i}]", f"target {channel.target!r} is not a listed agent"))
        elif channel.target in active and not active[channel.target].is_manager:
            issues.append(Issue(f"project.yaml channels[{i}]", f"target {channel.target!r} must be a manager (R31)"))

    if len({schedule.name for schedule in project.schedules}) != len(project.schedules):
        issues.append(Issue("project.yaml schedules", "two schedules have the same name"))
    for i, schedule in enumerate(project.schedules):
        issues += [Issue(f"project.yaml schedules[{i}]", problem) for problem in _schedule_problems(schedule, project, active)]
    if project.starts_often and len(project.project) + len(OFTEN) > MAX_SCHEDULE_NAMES:
        issues.append(
            Issue("project.yaml project", f"the name is longer than {MAX_SCHEDULE_NAMES - len(OFTEN)} characters, too long for a CronJob")
        )
    if len({event.when for event in project.events}) != len(project.events):
        issues.append(Issue("project.yaml events", "two entries have the same `when`"))
    for i, event in enumerate(project.events):
        issues += [Issue(f"project.yaml events[{i}]", problem) for problem in _event_problems(event, project, active)]

    if project.daily_limit:
        issues += [Issue("project.yaml daily_limit", problem) for problem in _time_zone_problems(project.daily_limit.time_zone)]
    if project.backlog:
        issues += [Issue("project.yaml backlog", problem) for problem in _backlog_problems(project.backlog, project, active)]

    environment_files = sorted([*(root / ENVIRONMENTS_DIR).glob("*.yaml"), *(root / ENVIRONMENTS_DIR).glob("*.Dockerfile")])
    environments = _load_environments(environment_files, issues)
    named = {spec.header.environment for spec in agents.values()}
    for file in environment_files:
        if file.stem not in named:
            issues.append(
                Issue(f"{ENVIRONMENTS_DIR}/{file.name}", f"no agent names it: add `environment: {file.stem}` to one, or delete it")
            )
    for name, spec in active.items():
        environment = spec.header.environment
        if environment is not None and environment not in {file.stem for file in environment_files}:
            missing = f"environments/{environment}.yaml or environments/{environment}.Dockerfile"
            issues.append(Issue(f"agents/{name}.md", f"environment {environment!r} does not exist: add {missing}"))
        for repo in spec.header.repos:
            if repo not in repo_names and not project.github_org:
                issues.append(Issue(f"agents/{name}.md", f"repo {repo!r} is not in project.yaml repos"))
        for server in spec.header.mcp_servers:
            if server == OWN_SERVER or not SERVER_NAME_RE.match(server):
                issues.append(
                    Issue(f"agents/{name}.md", f"MCP server name {server!r} must be letters, digits and dashes, and not {OWN_SERVER}")
                )

    if issues:
        return None, issues
    return Department(root=root, project=project, agents=active, environments=environments), []
