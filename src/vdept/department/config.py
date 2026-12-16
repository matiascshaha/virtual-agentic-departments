"""Project and agent configuration: project.yaml and each agent folder's soul.md header.

project.yaml defines the team (R13). Each agent is a folder under agents/ whose name is
the agent name (R25); its soul.md starts with a YAML header (between --- lines) holding
name, purpose and what it accepts, plus optional runtime settings.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
DEFAULT_MODEL = "claude-opus-5-5"


class ConfigError(Exception):
    """Raised when a config file cannot be read or parsed."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Repo(_Strict):
    name: str
    url: str
    branch: str = "main"
    review: Literal["quick", "standard", "deep"] = "standard"  # how deep the reviewer looks (R40)


class Route(_Strict):
    """Where a finished result goes next (R21). Deterministic: config, not a model."""

    from_: str = Field(alias="from")
    on: Literal["done", "blocked"] = "done"
    to: str

    @model_validator(mode="before")
    @classmethod
    def _yaml_on_key(cls, data):
        # YAML 1.1 reads a bare `on:` key as the boolean true.
        if isinstance(data, dict) and True in data:
            data = {**data}
            data["on"] = data.pop(True)
        return data


class Relationship(_Strict):
    """Optional limit on who an agent may message (R24). Absent means anyone."""

    agent: str
    can_message: list[str]


class Limits(_Strict):
    """Caps on how far managers split work (R3)."""

    max_depth: int = Field(default=3, ge=1)
    max_reports: int = Field(default=10, ge=1)


class Channel(_Strict):
    """A channel adapter and the manager it points at (R31)."""

    adapter: str
    target: str
    credentials: str | None = None


class CommonsRef(_Strict):
    """The shared commons of skills and MCP servers (R10): which repo, which version, which plugins."""

    url: str
    ref: str = "stable"  # a tag to follow, or an exact commit to pin
    plugins: list[str] = Field(default_factory=list)  # every agent gets these


class ReviewSettings(_Strict):
    """Who gets the lighter approval paths, and whether existing code is reviewed every night (R40)."""

    trusted_authors: list[str] = Field(default_factory=list)  # GitHub logins; everyone else always needs a person
    most_people: int = Field(default=2, ge=1, le=2)  # a High change never needs more people than this
    nightly: bool = False


class Project(_Strict):
    project: str
    repos: list[Repo] = Field(default_factory=list)
    shared_library: str | None = None
    context_repo: str | None = None
    agents: list[str]
    routes: list[Route] = Field(default_factory=list)
    relationships: list[Relationship] | None = None
    limits: Limits = Field(default_factory=Limits)
    channels: list[Channel] = Field(default_factory=list)
    commons: CommonsRef | None = None
    review: ReviewSettings = Field(default_factory=ReviewSettings)

    def repo(self, name: str) -> Repo | None:
        return next((r for r in self.repos if r.name == name), None)


class SoulHeader(_Strict):
    """The fixed soul.md header (R25) plus optional per-agent settings (R4, R5, R15, R35)."""

    name: str
    purpose: str
    accepts: str
    kind: Literal["manager", "worker", "reviewer"] = "worker"
    model: str = DEFAULT_MODEL
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    repos: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    plugins: list[str] = Field(default_factory=list)  # extra commons plugins for this agent
    web: bool = False  # opt in to the SDK's built-in WebFetch and WebSearch tools
    max_budget_usd: float = Field(default=5.0, gt=0)
    timeout_minutes: float = Field(default=30.0, gt=0)
    retries: int = Field(default=3, ge=0)


class AgentSpec(BaseModel):
    """One agent folder, loaded."""

    header: SoulHeader
    soul: str  # soul.md body, without the header
    workflow: str  # agents.md
    folder: Path

    @property
    def name(self) -> str:
        return self.header.name

    @property
    def is_manager(self) -> bool:
        return self.header.kind == "manager"

    @property
    def is_reviewer(self) -> bool:
        return self.header.kind == "reviewer"

    @property
    def is_always_on(self) -> bool:
        return self.is_manager or self.is_reviewer


def _read_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text())
    except FileNotFoundError as e:
        raise ConfigError(f"{path}: file not found") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    return data


def _format_validation(path: Path, err: ValidationError) -> str:
    lines = [f"{path}:"]
    for e in err.errors():
        loc = ".".join(str(p) for p in e["loc"]) or "(root)"
        lines.append(f"  {loc}: {e['msg']}")
    return "\n".join(lines)


def load_project(root: Path) -> Project:
    path = root / "project.yaml"
    data = _read_yaml(path)
    try:
        return Project.model_validate(data)
    except ValidationError as e:
        raise ConfigError(_format_validation(path, e)) from e


def split_header(text: str, path: Path) -> tuple[dict, str]:
    """Split a markdown file into its YAML header and body."""
    if not text.startswith("---"):
        raise ConfigError(f"{path}: must start with a '---' YAML header")
    parts = text.split("\n---", 1)
    if len(parts) != 2:
        raise ConfigError(f"{path}: header has no closing '---' line")
    raw_header = parts[0][3:]
    body = parts[1].lstrip("-").lstrip("\n")
    try:
        header = yaml.safe_load(raw_header) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML header: {e}") from e
    if not isinstance(header, dict):
        raise ConfigError(f"{path}: header must be a mapping")
    return header, body


def load_agent(folder: Path) -> AgentSpec:
    soul_path = folder / "soul.md"
    workflow_path = folder / "agents.md"
    if not soul_path.is_file():
        raise ConfigError(f"{soul_path}: file not found")
    if not workflow_path.is_file():
        raise ConfigError(f"{workflow_path}: file not found")
    header, body = split_header(soul_path.read_text(), soul_path)
    try:
        parsed = SoulHeader.model_validate(header)
    except ValidationError as e:
        raise ConfigError(_format_validation(soul_path, e)) from e
    return AgentSpec(header=parsed, soul=body, workflow=workflow_path.read_text(), folder=folder)


def load_agents(root: Path) -> dict[str, AgentSpec]:
    """Load every folder under agents/. Raises ConfigError on the first bad folder."""
    agents_dir = root / "agents"
    out: dict[str, AgentSpec] = {}
    if not agents_dir.is_dir():
        return out
    for folder in sorted(p for p in agents_dir.iterdir() if p.is_dir()):
        out[folder.name] = load_agent(folder)
    return out


def load_skill(root: Path, name: str) -> str:
    path = root / "skills" / name / "SKILL.md"
    return path.read_text()
