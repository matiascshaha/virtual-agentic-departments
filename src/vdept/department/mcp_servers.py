"""The MCP servers an agent's file lists (R10): pinned to an exact version, with no secrets in the file."""

from __future__ import annotations

import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

OWN_SERVER = "vdept"  # the name of the department's own tools
_SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|sk-ant-|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_|xox[abprs]-|AKIA[0-9A-Z]{16}|-----BEGIN|eyJ[\w-]{10,}\.[\w-]{10,}\.)"
)
_SECRET_NAME = re.compile(r"(token|secret|password|passwd|api[_-]?key|private[_-]?key|credential|authorization|cookie)", re.I)
_VARIABLE = re.compile(r"\$\{(\w+)\}")
_NPM_PINNED = re.compile(r"^(@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*@\d+\.\d+\.\d+([-+][\w.]+)?$", re.I)
_PY_PINNED = re.compile(r"^[A-Za-z0-9][\w.\-\[\],]*(==|@)\d+(\.\d+)*([\w.+-]*)$")


class McpServer(BaseModel):
    """A program to run in the agent's container (`command`), or a server that already runs somewhere (`url`)."""

    model_config = ConfigDict(extra="forbid")

    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.command is None) == (self.url is None):
            raise ValueError("give either a command or a url")
        if self.url is None and self.headers:
            raise ValueError("headers go with a url")
        if self.command is None and (self.args or self.env):
            raise ValueError("args and env go with a command")
        if self.url is not None and not re.match(r"^https?://\S+$", self.url):
            raise ValueError("url must start with https:// or http://")
        if self.command is not None and (problem := _pin_problem(self.command, self.args)):
            raise ValueError(problem)
        for name, value in (self.env | self.headers).items():
            if _SECRET_VALUE.search(value) or (_SECRET_NAME.search(name) and value and not _VARIABLE.search(value)):
                raise ValueError(f"{name} looks like a secret. Name an environment variable instead, such as ${{MY_TOKEN}}")
        if any(_SECRET_VALUE.search(text) for text in [*self.args, self.url or ""]):
            raise ValueError("an argument or the url looks like a secret. Name an environment variable instead, such as ${MY_TOKEN}")
        return self

    @property
    def variables(self) -> set[str]:
        """The environment variables it needs."""
        texts = [*self.args, *self.env.values(), *self.headers.values(), self.url or ""]
        return {name for text in texts for name in _VARIABLE.findall(text)}

    @property
    def python_package(self) -> str | None:
        """The pinned package of a `uvx` server."""
        package = _uvx_package(self.args) if self.command == "uvx" else None
        return package and (package if "==" in package else package.replace("@", "==", 1))


def _pin_problem(command: str, args: list[str]) -> str | None:
    """A server runs from an exact version, so it changes only when its definition does."""
    if command in ("npx", "bunx", "pnpx"):
        explicit = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-p", "--package")]
        pkg = explicit[0] if explicit else _first_operand(args, {"-c", "--call"})
        if pkg is None or not _NPM_PINNED.match(pkg):
            return f"pin the npm package to an exact version, for example some-mcp@1.2.3 (got {pkg!r})"
    elif command == "uvx":
        pkg = _uvx_package(args)
        if pkg is None or not _PY_PINNED.match(pkg):
            return f"pin the Python package to an exact version, for example some-mcp==1.2.3 (got {pkg!r})"
    elif command == "pipx":
        rest = args[args.index("run") + 1 :] if "run" in args else args
        pkg = _first_operand(rest, {"--spec", "--python"})
        spec = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a == "--spec"]
        pkg = spec[0] if spec else pkg
        if pkg is None or not _PY_PINNED.match(pkg):
            return f"pin the Python package to an exact version, for example some-mcp==1.2.3 (got {pkg!r})"
    elif command in ("docker", "podman"):
        if not any("@sha256:" in a for a in args):
            return "pin the container image by digest (image@sha256:...)"
    return None


def _uvx_package(args: list[str]) -> str | None:
    named = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--from"]
    return named[0] if named else _first_operand(args, {"--with", "--python", "-p", "--index", "--index-url"})


def _first_operand(args: list[str], takes_value: set[str]) -> str | None:
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in takes_value:
            skip = True
            continue
        if not a.startswith("-"):
            return a
    return None
