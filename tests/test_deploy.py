"""vd deploy and vd ship (R18).

helm and kubectl are faked: these check what deploy asks of the cluster and of Helm, and
that ship builds, pushes and deploys one version. A real cluster is not needed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from vdept.cli import app
from vdept.deploy import helm, images
from vdept.deploy.helm import DeployError, Target


class FakeCluster:
    """Answers kubectl the way a cluster would, and records every command."""

    def __init__(self, keda: bool = True, secret: bool = True, reachable: bool = True, eso: bool = True):
        self.keda, self.secret, self.reachable, self.eso = keda, secret, reachable, eso
        self.slack_secret = True
        self.secret_keys = ["ANTHROPIC_API_KEY", "GH_TOKEN", "VD_DATABASE"]
        self.calls: list[list[str]] = []

    def __call__(self, cmd):
        cmd = list(cmd)
        self.calls.append(cmd)
        if cmd[0] == "helm":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if not self.reachable:
            return subprocess.CompletedProcess(cmd, 1, "", "connection refused")
        if helm.KEDA_CRD in cmd:
            return subprocess.CompletedProcess(cmd, 0, f"customresourcedefinition/{helm.KEDA_CRD}\n" if self.keda else "", "")
        if helm.ESO_CRD in cmd:
            return subprocess.CompletedProcess(cmd, 0, f"customresourcedefinition/{helm.ESO_CRD}\n" if self.eso else "", "")
        if "slack-token" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "secret/slack-token\n" if self.slack_secret else "", "")
        if "secret" in cmd:
            assert any(a.startswith("go-template=") for a in cmd), "only the key names are read"
            return subprocess.CompletedProcess(cmd, 0, "\n".join(["secret", *self.secret_keys]) + "\n" if self.secret else "", "")
        raise AssertionError(f"unexpected command {cmd}")

    def helm(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "helm"]


@pytest.fixture
def cluster(monkeypatch):
    fake = FakeCluster()
    monkeypatch.setattr(helm, "run_quiet", fake)
    monkeypatch.setattr(helm, "run_streaming", fake)
    monkeypatch.setattr(helm.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    return fake


GCP_SECRETS = {
    "provider": {"gcpsm": {"projectID": "my-project"}},
    "keys": {"ANTHROPIC_API_KEY": "anthropic-api-key", "GH_TOKEN": "github-token", "VD_DATABASE": "vd-database"},
}


def values(keda: bool = True, worker_min: int = 0, worker_max: int = 3, external: dict | None = None) -> dict:
    return {
        "keda": {"enabled": keda},
        "secrets": {"name": "demo-secrets", "external": external or {"provider": {}, "keys": {}}},
        "agents": {"manager": {"minReplicas": 1, "maxReplicas": 1}, "worker": {"minReplicas": worker_min, "maxReplicas": worker_max}},
    }


def test_keda_is_needed_only_when_a_role_can_scale():
    assert helm.needs_keda(values())
    assert not helm.needs_keda(values(keda=False))
    assert not helm.needs_keda(values(worker_max=0))


def test_helm_command_targets_the_chosen_cluster_and_namespace():
    chart = Path("/d/deploy/chart")
    assert helm.helm_command("demo", chart, Target()) == ["helm", "upgrade", "--install", "demo", str(chart)]
    cmd = helm.helm_command("demo", chart, Target("agents", "kind-dev"), wait=True, timeout="10m")
    assert cmd[5:] == ["--namespace", "agents", "--create-namespace", "--kube-context", "kind-dev", "--wait", "--timeout", "10m"]


def test_preflight_stops_when_keda_is_missing(cluster):
    cluster.keda = False
    with pytest.raises(DeployError, match="KEDA is not installed(.|\n)*give every agent a minReplicas of at least 1"):
        helm.preflight(values(), Target(kube_context="kind-dev"))
    assert cluster.calls[0][:3] == ["kubectl", "--context", "kind-dev"]


def test_preflight_skips_keda_when_nothing_scales(cluster):
    cluster.keda = False
    assert helm.preflight(values(keda=False, worker_min=1), Target()) == []
    assert not any(helm.KEDA_CRD in c for c in cluster.calls)


def test_preflight_stops_when_keda_is_off_and_an_agent_would_never_run(cluster):
    with pytest.raises(DeployError, match="nothing would ever start worker"):
        helm.preflight(values(keda=False), Target())
    assert helm.preflight(values(keda=False, worker_max=0), Target()) == [], "0 and 0 is an agent paused on purpose"


def test_preflight_warns_about_a_missing_secret_in_the_namespace(cluster):
    cluster.secret = False
    [warning] = helm.preflight(values(), Target(namespace="agents"))
    assert "demo-secrets" in warning and "--namespace agents" in warning
    assert ["--namespace", "agents"] == cluster.calls[-1][1:3]


def test_preflight_warns_about_a_channel_without_its_tokens(cluster):
    with_slack = values() | {"channels": {"slack": {"target": "manager", "secret": "slack-token"}}}
    assert helm.preflight(with_slack, Target()) == []
    cluster.slack_secret = False
    [warning] = helm.preflight(with_slack, Target())
    assert "slack-token" in warning and "SLACK_APP_TOKEN" in warning


def test_preflight_names_the_keys_a_secret_is_missing(cluster):
    assert helm.preflight(values(), Target()) == []
    cluster.secret_keys = ["ANTHROPIC_API_KEY", "VD_DATABASE"]
    [warning] = helm.preflight(values(), Target())
    assert "no GH_TOKEN" in warning and "push branches" in warning
    cluster.secret_keys = []
    [warning] = helm.preflight(values(), Target())
    assert "no ANTHROPIC_API_KEY or GH_TOKEN or VD_DATABASE" in warning


def test_preflight_needs_external_secrets_to_fill_the_secret_from_a_manager(cluster):
    cluster.secret = False  # External Secrets creates it after the install
    assert helm.preflight(values(external=GCP_SECRETS), Target()) == []
    assert not any("secret" in c and helm.ESO_CRD not in c for c in cluster.calls)
    cluster.eso = False
    with pytest.raises(DeployError, match="External Secrets"):
        helm.preflight(values(external=GCP_SECRETS), Target())


def test_preflight_names_the_keys_a_secret_manager_does_not_fill(cluster):
    only_claude = {**GCP_SECRETS, "keys": {"ANTHROPIC_API_KEY": "anthropic-api-key", "VD_DATABASE": "vd-database"}}
    [warning] = helm.preflight(values(external=only_claude), Target())
    assert "secrets.external.keys" in warning and "no GH_TOKEN" in warning


def test_preflight_takes_the_github_and_slack_secrets_from_the_manager_too(cluster):
    cluster.slack_secret = False
    settings = values(
        external={**GCP_SECRETS, "others": {"slack-token": {"SLACK_BOT_TOKEN": "bot"}, "demo-app": {"VD_GITHUB_APP_KEY": "key"}}}
    )
    settings |= {"githubApp": {"secret": "demo-app"}, "channels": {"slack": {"secret": "slack-token"}}}
    assert helm.preflight(settings, Target()) == []
    settings["secrets"]["external"]["keys"] = {}
    cluster.eso = False
    with pytest.raises(DeployError, match="slack-token, demo-app from a secret manager"):
        helm.preflight(settings, Target())


def test_preflight_reports_an_unreachable_cluster(cluster):
    cluster.reachable = False
    with pytest.raises(DeployError, match="connection refused"):
        helm.preflight(values(), Target())


def test_preflight_needs_helm_but_not_kubectl(monkeypatch):
    monkeypatch.setattr(helm.shutil, "which", lambda tool: None)
    with pytest.raises(DeployError, match="helm is not installed"):
        helm.preflight(values(), Target())
    monkeypatch.setattr(helm.shutil, "which", lambda tool: "/usr/bin/helm" if tool == "helm" else None)
    [warning] = helm.preflight(values(), Target())
    assert "kubectl" in warning


def test_deploy_regenerates_the_chart_and_installs_it(department, cluster):
    result = CliRunner().invoke(app, ["deploy", "-p", str(department), "--version", "v7", "-n", "agents", "--wait"])
    assert result.exit_code == 0, result.output
    chart = department / "deploy" / "chart"
    assert yaml.safe_load((chart / "values.yaml").read_text())["image"]["version"] == "v7"
    [helm] = cluster.helm()
    assert helm[:5] == ["helm", "upgrade", "--install", "demo", str(chart.resolve())]
    assert "--wait" in helm and "agents" in helm
    assert "Deployed demo" in result.output


def test_deploy_stops_before_helm_when_keda_is_missing(department, cluster):
    cluster.keda = False
    result = CliRunner().invoke(app, ["deploy", "-p", str(department), "--version", "v7"])
    assert result.exit_code == 1
    assert "KEDA is not installed" in result.output
    assert cluster.helm() == []


def test_ship_needs_a_registry(department, cluster, monkeypatch):
    monkeypatch.delenv("VD_REGISTRY", raising=False)
    result = CliRunner().invoke(app, ["ship", "-p", str(department), "--version", "v7"])
    assert result.exit_code == 1
    assert "No registry set" in result.output
    assert cluster.helm() == []


def test_ship_builds_pushes_and_deploys_one_version(department, cluster, monkeypatch):
    steps = []
    monkeypatch.setattr(images, "build", lambda dept, ver, reg, **kw: steps.append(("build", ver, reg)) or [])
    monkeypatch.setattr(images, "push", lambda dept, ver, reg, **kw: steps.append(("push", ver, reg)) or [])
    result = CliRunner().invoke(app, ["ship", "-p", str(department), "--version", "v7", "--registry", "ghcr.io/me"])
    assert result.exit_code == 0, result.output
    assert steps == [("build", "v7", "ghcr.io/me"), ("push", "v7", "ghcr.io/me")]
    values = yaml.safe_load((department / "deploy" / "chart" / "values.yaml").read_text())
    assert values["image"] == {**values["image"], "registry": "ghcr.io/me", "version": "v7"}
    assert len(cluster.helm()) == 1


def test_a_clusters_own_file_says_where_its_images_go_and_stays_out_of_values_yaml(department, cluster, monkeypatch, tmp_path):
    steps, mac, more = [], tmp_path / "mac.yaml", tmp_path / "more.yaml"
    mac.write_text("image: {registry: 'localhost:5001'}\npostgres: {enabled: true}\n")
    more.write_text("agents: {worker: {maxReplicas: 2}}\n")
    monkeypatch.setenv("VD_REGISTRY", "ghcr.io/me")
    monkeypatch.setattr(images, "build", lambda dept, ver, reg, **kw: steps.append(reg) or [])
    monkeypatch.setattr(images, "push", lambda dept, ver, reg, **kw: steps.append(reg) or [])
    cluster.secret_keys = ["ANTHROPIC_API_KEY", "GH_TOKEN"]
    ship = ["ship", "-p", str(department), "--version", "v7", "--values", str(mac), "-f", str(more)]
    result = CliRunner().invoke(app, ship)
    assert result.exit_code == 0, result.output
    assert steps == ["localhost:5001"] * 2 and "warning" not in result.output
    [helm] = cluster.helm()
    assert helm[5:9] == ["--values", str(mac), "--values", str(more)], "in this order: the last one wins"
    values = yaml.safe_load((department / "deploy" / "chart" / "values.yaml").read_text())
    assert values["image"]["registry"] == "ghcr.io/me" and not values["postgres"]["enabled"]

    result = CliRunner().invoke(app, [*ship, "--registry", "ghcr.io/me"])
    assert result.exit_code == 1 and "Leave one out" in result.output


def test_preflight_asks_only_for_the_keys_that_the_chart_does_not_make(cluster):
    cluster.secret_keys = [helm.PLAN_TOKEN]
    made = values() | {"postgres": {"enabled": True}, "githubApp": {"secret": "slack-token"}}
    assert helm.preflight(made, Target()) == []
    cluster.slack_secret = False  # it stands for any other secret
    [warning] = helm.preflight(made, Target())
    assert "no GitHub token until you create it" in warning
    cluster.secret = False
    assert "no ANTHROPIC_API_KEY. Create it" in helm.preflight(made, Target())[0]


def test_ship_stops_when_the_build_fails(department, cluster, monkeypatch):
    def broken(*args, **kwargs):
        raise images.ImageError("docker is not installed or not on PATH.")

    monkeypatch.setattr(images, "build", broken)
    result = CliRunner().invoke(app, ["ship", "-p", str(department), "--version", "v7", "--registry", "ghcr.io/me"])
    assert result.exit_code == 1
    assert "docker is not installed" in result.output
    assert cluster.helm() == []


def test_agents_wait_for_nats_and_postgres_when_told_to(monkeypatch):
    """In a cluster the agents can start before them: with VD_NATS_WAIT they retry instead of crashing."""
    import asyncio

    from vdept import cli
    from vdept.backends import nats as nats_backend
    from vdept.messages.naming import Names
    from vdept.records import postgres
    from vdept.records.memory import MemoryRecords

    attempts, database = [], []

    async def slow_database(url, schema):
        database.append(url)
        if len(database) < 3:
            raise postgres.RecordsUnavailable("Cannot reach Postgres")
        return MemoryRecords()

    async def flaky(url, names, records):
        attempts.append(url)
        if len(attempts) < 3:
            raise nats_backend.BackendUnavailable("Cannot reach NATS")
        return "backend"

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(nats_backend, "nats_backend", flaky)
    monkeypatch.setattr(postgres, "open_records", slow_database)
    monkeypatch.setattr(cli.asyncio, "sleep", no_sleep)
    monkeypatch.setenv("VD_NATS_WAIT", "60")
    assert asyncio.run(cli._connect("nats://bus:4222", "postgresql://db", Names("demo"))) == "backend"
    assert len(attempts) == 3 and len(database) == 3

    attempts.clear()
    monkeypatch.setenv("VD_NATS_WAIT", "0")
    with pytest.raises(cli.typer.Exit):
        asyncio.run(cli._connect("nats://bus:4222", "postgresql://db", Names("demo")))
    assert len(attempts) == 1
