"""The MCP servers an agent's file lists (R10): pinned to an exact version, with no secrets in the file."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

OWN_SERVER = "vdept"  # the name of the department's own tools
_SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|sk-ant-|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_|xox[abprs]-|AKIA[0-9A-Z]{16}|-----BEGIN"
    r"|eyJ[\w-]{10,}\.[\w-]{10,}\.|://[^/\s:@]*:(?!\$\{)[^/\s@]+@)"
)
_SECRET_NAME = re.compile(
    r"(token(?!s)|secret|password|passwd|api[_-]?key|private[_-]?key|credential|authorization|cookie)(?!.*_url$)", re.I
)
_VARIABLE = re.compile(r"\$\{(\w+)\}")
_ONLY_A_VARIABLE = re.compile(r"^(\w+[ =])?\$\{\w+\}$")  # with a scheme in front, as in `Bearer ${TOKEN}`
_NPM_PINNED = re.compile(r"^(@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*@\d+\.\d+\.\d+([-+][\w.]+)?$", re.I)
_PY_PINNED = re.compile(r"^[A-Za-z0-9][\w.-]*(\[[\w.,-]+\])?(==|@)\d+(\.\d+)*[\w.+-]*$")
_GIT_PINNED = re.compile(r"^git\+https://[\w.-]+(/[\w.-]+)+@[0-9a-f]{40}(#subdirectory=[\w./-]+)?$")  # only after --from
_UVX_OPTIONS = {"--from", "--with", "--python", "-p", "--index", "--default-index", "--index-url", "--extra-index-url"}
_NPX_OPTIONS = {"--package", "-p"}
_NPX_FLAGS = {"--yes", "-y"}
_OTHER_LAUNCHERS = {"uv", "pipx", "npm", "pnpm", "pnpx", "yarn", "bun", "bunx", "docker", "podman"}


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
        for name, value in (self.env | self.headers).items():
            if _SECRET_VALUE.search(value) or (_SECRET_NAME.search(name) and value and not _ONLY_A_VARIABLE.match(value)):
                raise ValueError(f"{name} looks like a secret. Name an environment variable instead, such as ${{MY_TOKEN}}")
        if any(_SECRET_VALUE.search(text) for text in [*self.args, self.url or ""]):
            raise ValueError("an argument or the url looks like a secret. Name an environment variable instead, such as ${MY_TOKEN}")
        if self.command is not None:
            _check_pinned(self.command, self.args)
        return self

    @property
    def variables(self) -> set[str]:
        """The environment variables it needs."""
        texts = [self.command or "", *self.args, *self.env.values(), *self.headers.values(), self.url or ""]
        return {name for text in texts for name in _VARIABLE.findall(text)}

    @property
    def uvx_options(self) -> list[str] | None:
        """For a server started with uvx: the options that install the same packages ahead of time."""
        if self.command is None or Path(self.command).name != "uvx":
            return None
        options, rest = _split_args(self.args, _UVX_OPTIONS)
        if "--from" not in dict(options):
            options.append(("--from", re.sub(r"(?<!=)@", "==", rest[0], count=1)))
        return [part for option in options for part in option]


def _check_pinned(command: str, args: list[str]) -> None:
    """A server runs from an exact version, so it changes only when its definition does."""
    launcher = Path(command).name
    if launcher in _OTHER_LAUNCHERS:
        raise ValueError(f"start the server with uvx or npx instead of {launcher}, so its version can be checked")
    if launcher == "uvx":
        options, rest = _split_args(args, _UVX_OPTIONS)
        source = [value for name, value in options if name == "--from"]
        named = source or rest[:1]
        packages = [package for package in named if not (source and _GIT_PINNED.match(package))]
        packages += [value for name, value in options if name == "--with"]
        pinned, example = _PY_PINNED, "some-mcp==1.2.3"
    elif launcher == "npx":
        options, rest = _split_args(args, _NPX_OPTIONS, _NPX_FLAGS)
        named = packages = [value for _, value in options] or rest[:1]
        pinned, example = _NPM_PINNED, "some-mcp@1.2.3"
    else:
        return
    if not named:
        raise ValueError(f"name the package to run, for example {example}")
    for package in packages:
        if not pinned.match(package) or (package not in named and "==" not in package):  # uvx reads --with x@1.0 as a file
            raise ValueError(f"pin {package!r} to an exact version, for example {example}")


def _split_args(args: list[str], options: set[str], flags: set[str] = frozenset()) -> tuple[list[tuple[str, str]], list[str]]:
    """Split a launcher's arguments into its own options and the rest, which starts with the program to run."""
    given, rest = [], list(args)
    while rest and rest[0].startswith("-"):
        name, joined, value = rest.pop(0).partition("=")
        if name in flags and not joined:
            continue
        if name not in options:
            raise ValueError(f"the option {name} is not supported. Supported: {', '.join(sorted(options | flags))}")
        if not joined:
            if not rest:
                raise ValueError(f"{name} needs a value")
            value = rest.pop(0)
        given.append((name, value))
    return given, rest
