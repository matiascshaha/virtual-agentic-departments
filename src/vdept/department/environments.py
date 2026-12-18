"""Environments (R42): the container an agent runs in, as a list of packages or as a Dockerfile."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

ENVIRONMENTS_DIR = "environments"
_VERSION = r"[A-Za-z0-9]([A-Za-z0-9.+~:-]*[A-Za-z0-9])?"
# These names go into a Dockerfile. npm and pip packages need an exact version, so a later build installs the same one.
# For apt it is optional, because Debian removes old versions. An apt name must not end in '-', which tells apt to remove the package.
_PACKAGE = {
    "apt": re.compile(rf"[a-z0-9][a-z0-9.+-]*[a-z0-9+](={_VERSION})?"),
    "npm": re.compile(r"(@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*@\d+\.\d+\.\d+([-+][A-Za-z0-9.+-]+)?"),
    "pip": re.compile(rf"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?(\[[A-Za-z0-9._,-]+\])?=={_VERSION}"),
}
_EXAMPLE = {"apt": "chromium", "npm": "prettier@3.4.2", "pip": "ruff==0.14.8"}


class Packages(BaseModel):
    """The packages to install, by package manager."""

    model_config = ConfigDict(extra="forbid")

    apt: list[str] = Field(default_factory=list)
    npm: list[str] = Field(default_factory=list)
    pip: list[str] = Field(default_factory=list)

    @field_validator("apt", "npm", "pip")
    @classmethod
    def _plain_names(cls, names: list[str], info: ValidationInfo) -> list[str]:
        for name in names:
            if not _PACKAGE[info.field_name].fullmatch(name):
                version = "" if info.field_name == "apt" else " with an exact version"
                raise ValueError(f"{name!r} must be a package name{version}, such as {_EXAMPLE[info.field_name]}")
        return names


class PackageList(BaseModel):
    """The contents of environments/<name>.yaml."""

    model_config = ConfigDict(extra="forbid")

    packages: Packages


@dataclass(frozen=True)
class Environment:
    file: Path
    packages: Packages | None  # None when the file is a Dockerfile
