"""Validation before shipping (R26).

Checks every agent folder, unique names, that every reference exists (routes,
relationships, channel targets, repos, skills) and that the department has a manager role.
Any error stops build, deploy and run.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..github import github_name
from .config import NAME_RE, AgentSpec, ConfigError, Project, load_agent, load_project
from .routing import HUMAN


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


def validate(root: Path) -> tuple[Department | None, list[Issue]]:
    issues: list[Issue] = []
    try:
        project = load_project(root)
    except ConfigError as e:
        return None, [Issue("project.yaml", str(e))]

    if not NAME_RE.match(project.project):
        issues.append(Issue("project.yaml", f"project name {project.project!r} must be lowercase letters, digits and dashes"))

    agents_dir = root / "agents"
    folders = sorted(p for p in agents_dir.iterdir() if p.is_dir()) if agents_dir.is_dir() else []
    agents: dict[str, AgentSpec] = {}
    seen_lower: dict[str, str] = {}
    for folder in folders:
        where = f"agents/{folder.name}"
        if not NAME_RE.match(folder.name):
            issues.append(Issue(where, "folder name must be lowercase letters, digits and dashes (it is the agent name)"))
        if folder.name.lower() in seen_lower:
            issues.append(Issue(where, f"name clashes with agents/{seen_lower[folder.name.lower()]}"))
        seen_lower[folder.name.lower()] = folder.name
        try:
            spec = load_agent(folder)
        except ConfigError as e:
            issues.append(Issue(where, str(e)))
            continue
        if spec.header.name != folder.name:
            issues.append(Issue(f"{where}/soul.md", f"name {spec.header.name!r} must match the folder name {folder.name!r}"))
        agents[folder.name] = spec

    listed = set(project.agents)
    for name in project.agents:
        if name not in agents and not (agents_dir / name).is_dir():
            issues.append(Issue("project.yaml", f"agent {name!r} is listed but agents/{name}/ does not exist"))
    if len(listed) != len(project.agents):
        issues.append(Issue("project.yaml", "agents list has duplicates"))
    for name in agents:
        if name not in listed:
            issues.append(Issue(f"agents/{name}", "folder exists but the agent is not listed in project.yaml"))

    active = {n: a for n, a in agents.items() if n in listed}
    managers = [n for n, a in active.items() if a.is_manager]
    if not managers:
        issues.append(Issue("project.yaml", "the department has no manager role (an agent with kind: manager is required)"))

    if len([a for a in active.values() if a.is_reviewer]) > 1:
        issues.append(Issue("project.yaml", "only one agent can have kind: reviewer, because it covers every repo"))

    for name, agent in active.items():
        ignored = [setting for setting in ("skills", "plugins", "web", "effort", "repos") if getattr(agent.header, setting)]
        if agent.is_reviewer and ignored:
            issues.append(Issue(f"agents/{name}/soul.md", f"the reviewer does not use {', '.join(ignored)}; remove it"))
    for repo in project.repos:
        if "github.com" in repo.url.lower() and github_name(repo.url) is None:
            issues.append(Issue("project.yaml", f"{repo.url!r} is not a GitHub repo address such as github.com/owner/name"))

    repo_names = [r.name for r in project.repos]
    if len(set(repo_names)) != len(repo_names):
        issues.append(Issue("project.yaml", "repos have duplicate names"))
    for field_name in ("shared_library", "context_repo"):
        value = getattr(project, field_name)
        if value and value not in repo_names:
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

    for i, channel in enumerate(project.channels):
        if channel.target not in listed:
            issues.append(Issue(f"project.yaml channels[{i}]", f"target {channel.target!r} is not a listed agent"))
        elif channel.target in active and not active[channel.target].is_manager:
            issues.append(Issue(f"project.yaml channels[{i}]", f"target {channel.target!r} must be a manager (R31)"))

    for name, spec in active.items():
        for repo in spec.header.repos:
            if repo not in repo_names:
                issues.append(Issue(f"agents/{name}/soul.md", f"repo {repo!r} is not in project.yaml repos"))
        if spec.header.plugins and project.commons is None:
            issues.append(Issue(f"agents/{name}/soul.md", "lists plugins, but project.yaml has no commons"))
        for skill in spec.header.skills:
            if not (root / "skills" / skill / "SKILL.md").is_file():
                issues.append(Issue(f"agents/{name}/soul.md", f"skill {skill!r} not found at skills/{skill}/SKILL.md"))

    if issues:
        return None, issues
    return Department(root=root, project=project, agents=active), []
