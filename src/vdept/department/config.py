"""Project and agent configuration: project.yaml and each agent's file.

project.yaml defines the team (R13). Each agent is one file, agents/<name>.md (R25): a YAML
header (between --- lines) holding name, purpose and what it accepts, plus optional runtime
settings, then the agent's system prompt. Each environment is one file in environments/ (R42).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .environments import Environment, PackageList
from .mcp_servers import McpServer

NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,38}[a-z0-9])?$")
NAME_RULE = "must be lowercase letters, digits and dashes, and not end in a dash"
DEFAULT_MODEL = "claude-opus-5-6"
MODELS = {  # the newest of each family, for a person who asks for one by name (R74)
    "opus": DEFAULT_MODEL,
    "sonnet": "claude-sonnet-5-6",
    "haiku": "claude-haiku-5-5",
    "fable": "claude-fable-5-2",
}
CONTEXT_REPO = "vd-context"  # the default with github_org: without a context repo no manager can finish


class ConfigError(Exception):
    """Raised when a config file cannot be read or parsed."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Repo(_Strict):
    name: str
    url: str
    branch: str = "main"


class FoundRepo(Repo):
    """One of the organization's repos, as GitHub lists it (R52). Nobody writes these in project.yaml."""

    description: str = ""
    is_private: bool = False
    pushed_at: str = ""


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
    """Caps on how far managers split work (R3), and on how many agents work at once, over all machines (R64)."""

    max_depth: int = Field(default=3, ge=1)
    max_reports: int = Field(default=10, ge=1)
    max_agents: int = Field(default=6, ge=2)  # one place is always left for managers


class PullReviews(_Strict):
    """Which GitHub App the reviewer is, and how it decides who has to approve a pull request (R40)."""

    app_id: int | None = None  # its own App, not the one of the other agents
    accounts: list[str] = Field(
        default_factory=list
    )  # reviews only in these; a public App can be installed by strangers, and they would spend
    # Their Low changes need no approval, and a person counts as one on what they or Claude wrote. A GitHub App's name ends in [bot]
    trusted_authors: list[str] = Field(default_factory=list)
    most_people: Literal[1, 2] = 2  # what a High change needs; 1 for a team of one


class Channel(_Strict):
    """A channel adapter and the manager it points at (R31)."""

    adapter: Literal["slack"]
    target: str
    credentials: str = "slack-token"  # the Kubernetes secret with the channel's tokens
    people: list[Annotated[str, Field(pattern=r"^[UW][A-Z0-9]+$")]] | None = None  # member ids of who may use VD (R80). None: all


OFTEN = "often"  # the CronJob that runs every 5 minutes. No schedule can have this name


class _StartsByItself(_Strict):
    """What a request that no person sends needs: a manager and, optionally, a place in Slack."""

    target: str
    slack_channel: str | None = None  # the id of the channel where it gets a thread

    @property
    def conversation(self) -> str | None:
        return f"slack-channel:{self.slack_channel}" if self.slack_channel else None


class Schedule(_StartsByItself):
    """A request that starts by itself every day (R39)."""

    name: str
    at: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")  # quote it: YAML reads 12:00 as the number 720
    time_zone: str
    request: str


class WorkEvent(_StartsByItself):
    """Something that happens outside and starts a request by itself (R63)."""

    when: Literal["main-fails"]  # a check fails on the main branch of one of the GitHub repos


class DailyLimit(_Strict):
    """Once the department has spent this much today, work that VD started by itself waits until tomorrow (R62)."""

    usd: float = Field(gt=0)
    time_zone: str


class Backlog(_StartsByItself):
    """VD starts the goals on the person's list by itself (R61)."""

    target: str = "manager"
    at_once: int = Field(default=1, ge=1)  # goals that agents work on at the same time


class Project(_Strict):
    project: str
    github_org: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")  # VD works on all of its repos (R52)
    repos: list[Repo] = Field(default_factory=list)  # with github_org, only what is not there or needs another branch
    shared_library: str | None = None
    context_repo: str | None = None
    merged_by: Literal["person", "vd"] = "person"  # who merges on GitHub (R40, runtime/merging.py)
    agents: list[str]
    routes: list[Route] = Field(default_factory=list)
    relationships: list[Relationship] | None = None
    limits: Limits = Field(default_factory=Limits)
    pull_reviews: PullReviews = Field(default_factory=PullReviews)
    channels: list[Channel] = Field(default_factory=list)
    schedules: list[Schedule] = Field(default_factory=list)
    events: list[WorkEvent] = Field(default_factory=list)
    daily_limit: DailyLimit | None = None
    backlog: Backlog | None = None

    @model_validator(mode="after")
    def _plans_need_a_place(self) -> Project:
        if self.github_org and self.context_repo is None:
            self.context_repo = CONTEXT_REPO
        return self

    @property
    def starts_often(self) -> bool:
        """Whether `vd start-due` has to run every 5 minutes, and not only at the times of the schedules."""
        return bool(self.events or self.backlog or self.daily_limit)


def model_name(model: str) -> str:
    """How a person calls it: Sonnet 5.6."""
    found = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?", model)
    return f"{found[1].capitalize()} {'.'.join(filter(None, found.groups()[1:]))}" if found else model


class AgentHeader(_Strict):
    """The fixed header of an agent's file (R25) plus optional per-agent settings (R4, R5, R15, R35)."""

    name: str
    purpose: str
    accepts: str
    kind: Literal["manager", "worker", "reviewer"] = "worker"
    always_on: bool | None = None  # false: scales to zero when idle. Unset: true except for workers (R1)
    model: str = DEFAULT_MODEL
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    environment: str | None = None  # the container it runs in (R42); None is the base image
    repos: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)  # folders, or links to folders on GitHub (R10)
    mcp_servers: dict[str, McpServer] = Field(default_factory=dict)
    web: bool = False  # opt in to the SDK's built-in WebFetch and WebSearch tools
    max_budget_usd: float = Field(default=5.0, gt=0)
    timeout_minutes: float = Field(default=30.0, gt=0)
    retries: int = Field(default=3, ge=0)


class AgentSpec(BaseModel):
    """One agent's file, loaded."""

    header: AgentHeader
    prompt: str  # the file's body, without the header
    version: str  # of the file, as git names it, so `git log --find-object=<version>` finds the commit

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
        if self.header.always_on is None:
            return self.header.kind != "worker"
        return self.header.always_on


def _read_text(path: Path) -> str:
    try:
        return path.read_text()
    except FileNotFoundError as e:
        raise ConfigError(f"{path}: file not found") from e
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"{path}: cannot be read as a text file: {e}") from e


def _read_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(_read_text(path))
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


def load_agent(path: Path) -> AgentSpec:
    header, body = split_header(_read_text(path), path)
    try:
        parsed = AgentHeader.model_validate(header)
    except ValidationError as e:
        raise ConfigError(_format_validation(path, e)) from e
    content = path.read_bytes()
    version = hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()[:12]
    return AgentSpec(header=parsed, prompt=body, version=version)


def load_environment(path: Path) -> Environment:
    if path.suffix == ".Dockerfile":
        _read_text(path)
        return Environment(path, None)
    try:
        return Environment(path, PackageList.model_validate(_read_yaml(path)).packages)
    except ValidationError as e:
        raise ConfigError(_format_validation(path, e)) from e
