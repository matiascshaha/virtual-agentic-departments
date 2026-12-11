"""vd deploy and vd ship (R18), with docker and helm recorded instead of run."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import git
from typer.testing import CliRunner

from vdept import deploy, images
from vdept.cli import app


def test_helm_args():
    assert deploy.helm_args("demo", Path("/c")) == ["upgrade", "--install", "demo", "/c"]
    assert deploy.helm_args("demo", Path("/c"), "agents", "kind-dev", True) == [
        "upgrade", "--install", "demo", "/c",
        "--namespace", "agents", "--create-namespace", "--kube-context", "kind-dev", "--wait", "--timeout", "10m",
    ]  # fmt: skip


def test_apply_needs_a_chart(tmp_path):
    with pytest.raises(deploy.DeployError, match="Run `vd generate` first"):
        deploy.apply("demo", tmp_path, helm=lambda args: None)


@pytest.fixture
def recorded(monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(images, "run_docker", lambda args, cwd=None: calls.append(["docker", *args]))
    monkeypatch.setattr(deploy, "run_helm", lambda args: calls.append(["helm", *args]))
    monkeypatch.delenv("VD_REGISTRY", raising=False)
    return calls


def test_deploy_regenerates_the_chart_then_applies_it(department, recorded):
    result = CliRunner().invoke(app, ["deploy", "-p", str(department), "--version", "v2", "-n", "agents"])
    assert result.exit_code == 0, result.output
    chart = department / "deploy" / "chart"
    assert yaml.safe_load((chart / "values.yaml").read_text())["image"]["version"] == "v2"
    assert recorded == [["helm", "upgrade", "--install", "demo", str(chart), "--namespace", "agents", "--create-namespace"]]
    assert not any(c[0] == "docker" for c in recorded)


def test_ship_builds_pushes_and_deploys_one_version(department, recorded):
    (department / ".gitignore").write_text(".vdept/\n")
    git(department, "init", "-q", "-b", "main")
    git(department, "add", "-A")
    git(department, "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "-m", "dept")
    sha = git(department, "rev-parse", "--short=12", "HEAD").strip()

    result = CliRunner().invoke(app, ["ship", "-p", str(department), "--registry", "ghcr.io/me"])
    assert result.exit_code == 0, result.output
    kinds = [c[1] if c[0] == "docker" else "helm" for c in recorded]
    assert kinds == ["build", "build", "build", "tag", "push", "tag", "push", "helm"]
    assert ["docker", "push", f"ghcr.io/me/demo-worker:{sha}"] in recorded
    values = yaml.safe_load((department / "deploy" / "chart" / "values.yaml").read_text())
    assert values["image"] == {**values["image"], "registry": "ghcr.io/me", "version": sha}  # not -dirty: the chart is not in the image


def test_ship_needs_a_registry(department, recorded):
    result = CliRunner().invoke(app, ["ship", "-p", str(department), "--version", "v1"])
    assert result.exit_code == 1
    assert "No registry set" in result.output
    assert not any(c[0] == "helm" for c in recorded)


def test_deploy_stops_on_validation_errors(department, recorded):
    (department / "agents" / "worker" / "soul.md").unlink()
    result = CliRunner().invoke(app, ["deploy", "-p", str(department), "--version", "v1"])
    assert result.exit_code == 1
    assert recorded == []
