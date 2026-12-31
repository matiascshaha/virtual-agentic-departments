"""vd generate (R16, R18, R20) and vd setup.

Helm itself is not needed: these check the chart's files and values. VD_HELM=1 also runs
`helm lint` and `helm template` when helm is installed.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import nats
import pytest
import yaml
from conftest import add_agent, add_reviewer, edit_header
from typer.testing import CliRunner

from vdept.cli import app
from vdept.department.validate import validate
from vdept.deploy import chart


def generate(department, *args: str):
    result = CliRunner().invoke(app, ["generate", "-p", str(department), "--version", "v1", *args])
    assert result.exit_code == 0, result.output
    out = department / "deploy" / "chart"
    return out, yaml.safe_load((out / "values.yaml").read_text()), result.output


def test_generate_writes_one_chart_for_the_department(department):
    out, values, output = generate(department, "--registry", "ghcr.io/me")
    assert {p.name for p in (out / "templates").iterdir()} == {
        "_helpers.tpl",
        "agents.yaml",
        "channels.yaml",
        "desk.yaml",
        "github-token.yaml",
        "nats.yaml",
        "passwords.yaml",
        "postgres.yaml",
        "schedules.yaml",
        "secrets.yaml",
        "setup-job.yaml",
    }
    meta = yaml.safe_load((out / "Chart.yaml").read_text())
    assert (meta["name"], meta["appVersion"]) == ("demo", "v1")
    assert values["image"] == {"registry": "ghcr.io/me", "version": "v1", "pullPolicy": "IfNotPresent", "pullSecrets": []}
    assert values["project"] == "demo"
    assert values["nats"]["enabled"] is True
    assert "helm upgrade --install demo" in output
    assert values["channels"] == {}


def test_managers_stay_on_and_workers_scale_from_zero(department):
    _, values, _ = generate(department)
    manager, worker = values["agents"]["manager"], values["agents"]["worker"]
    assert (manager["kind"], manager["minReplicas"], manager["maxReplicas"]) == ("manager", 1, 1)
    assert (worker["kind"], worker["minReplicas"], worker["maxReplicas"]) == ("worker", 0, 3)
    assert worker["queues"] == [{"stream": "VD_DEMO_WORK", "consumer": "role-worker"}]
    assert [q["consumer"] for q in manager["queues"]] == ["requests-manager", "role-manager", "mail-manager"]
    assert worker["cooldownSeconds"] == worker["terminationGracePeriodSeconds"] == 30 * 60


def test_regenerating_keeps_user_values_and_follows_the_department(department):
    out, values, _ = generate(department, "--registry", "ghcr.io/me")
    values["agents"]["worker"]["maxReplicas"] = 10
    values["agents"]["worker"]["resources"] = {"limits": {"memory": "2Gi"}}
    values["nats"] = {**values["nats"], "enabled": False, "url": "nats://bus:4222"}
    values["agents"]["gone"] = {"kind": "worker"}
    (out / "values.yaml").write_text(yaml.safe_dump(values))

    _, again, _ = generate(department, "--version", "v2")
    assert again["image"]["version"] == "v2"
    assert again["image"]["registry"] == "ghcr.io/me"
    assert again["agents"]["worker"]["maxReplicas"] == 10
    assert again["agents"]["worker"]["resources"] == {"limits": {"memory": "2Gi"}}
    assert again["nats"]["url"] == "nats://bus:4222" and again["nats"]["enabled"] is False
    assert set(again["agents"]) == {"manager", "worker"}


def test_an_agents_file_decides_whether_it_is_always_on(department):
    edit_header(department, "manager", "always_on: false")
    edit_header(department, "worker", "always_on: true")
    _, values, _ = generate(department)
    copies = {name: (a["minReplicas"], a["maxReplicas"]) for name, a in values["agents"].items()}
    assert copies == {"manager": (0, 1), "worker": (1, 3)}


def test_users_min_copies_are_kept_until_the_agents_file_changes(department):
    out, values, _ = generate(department)
    values["agents"]["manager"]["minReplicas"] = values["agents"]["manager"]["maxReplicas"] = 2
    (out / "values.yaml").write_text(yaml.safe_dump(values))
    _, again, output = generate(department)
    assert again["agents"]["manager"]["minReplicas"] == 2 and "minReplicas" not in output

    edit_header(department, "manager", "always_on: false")
    _, changed, output = generate(department)
    assert (changed["agents"]["manager"]["minReplicas"], changed["agents"]["manager"]["maxReplicas"]) == (0, 2)
    assert "manager: minReplicas 2 -> 0, because its file now lets it scale to zero" in output

    changed["agents"]["manager"]["minReplicas"] = 1
    (out / "values.yaml").write_text(yaml.safe_dump(changed))
    _, kept, _ = generate(department)
    assert kept["agents"]["manager"]["minReplicas"] == 1


def test_a_new_kind_that_changes_min_copies_is_explained(department):
    add_agent(department, "lead")
    generate(department)
    edit_header(department, "lead", "kind: manager")
    _, values, output = generate(department)
    assert values["agents"]["lead"]["minReplicas"] == 1
    assert "lead: minReplicas 0 -> 1, because its file now keeps it always on" in output


def test_a_chart_from_before_always_on_follows_the_agents_file(department):
    out, values, _ = generate(department)
    for agent in values["agents"].values():
        del agent["alwaysOn"]
    values["agents"]["worker"]["minReplicas"] = 2
    (out / "values.yaml").write_text(yaml.safe_dump(values))
    edit_header(department, "manager", "always_on: false")
    _, again, _ = generate(department)
    assert (again["agents"]["manager"]["minReplicas"], again["agents"]["worker"]["minReplicas"]) == (0, 2)


def with_slack(department, **settings) -> None:
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["channels"] = [{"adapter": "slack", "target": "manager", **settings}]
    (department / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))


def test_a_channel_follows_the_department_and_keeps_its_resources(department):
    with_slack(department)
    out, values, _ = generate(department)
    assert values["channels"] == {"slack": {"target": "manager", "secret": "slack-token", "resources": {}}}
    values["channels"]["slack"]["resources"] = {"limits": {"memory": "256Mi"}}
    (out / "values.yaml").write_text(yaml.safe_dump(values))
    with_slack(department, credentials="my-slack")
    _, again, _ = generate(department)
    assert again["channels"]["slack"] == {"target": "manager", "secret": "my-slack", "resources": {"limits": {"memory": "256Mi"}}}


def with_schedule(department, at: str) -> None:
    project = yaml.safe_load((department / "project.yaml").read_text())
    nightly = {"name": "tidy", "at": at, "time_zone": "Europe/Paris", "target": "manager", "request": "Tidy up."}
    (department / "project.yaml").write_text(yaml.safe_dump(project | {"schedules": [nightly]}, sort_keys=False))


def test_a_schedule_becomes_a_cron_job_that_follows_the_department(department):
    with_schedule(department, "02:05")
    out, values, _ = generate(department)
    assert values["schedules"] == {
        "tidy": {"cron": "5 2 * * *", "timeZone": "Europe/Paris", "target": "manager", "asksGitHub": False, "resources": {}}
    }
    values["schedules"]["tidy"]["resources"] = {"limits": {"memory": "256Mi"}}
    (out / "values.yaml").write_text(yaml.safe_dump(values))
    with_schedule(department, "13:30")
    _, again, _ = generate(department)
    assert again["schedules"]["tidy"]["cron"] == "30 13 * * *"
    assert again["schedules"]["tidy"]["resources"] == {"limits": {"memory": "256Mi"}}


def with_event(department) -> None:
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["repos"][0]["url"] = "github.com/acme/backend"
    (department / "project.yaml").write_text(yaml.safe_dump(project | {"events": [{"when": "main-fails", "target": "manager"}]}))


def test_events_get_one_cron_job_every_5_minutes(department):
    with_schedule(department, "02:05")
    before = (department / "project.yaml").read_text()
    with_event(department)
    _, values, _ = generate(department)
    often = {"cron": "*/5 * * * *", "timeZone": "Etc/UTC", "target": "manager", "asksGitHub": True, "resources": {}}
    assert values["schedules"]["often"] == often and values["schedules"]["tidy"]["asksGitHub"]
    (department / "project.yaml").write_text(before)
    _, again, _ = generate(department)
    assert set(again["schedules"]) == {"tidy"} and not again["schedules"]["tidy"]["asksGitHub"]


@pytest.mark.parametrize("more", [{}, {"backlog": {"target": "manager"}}])
def test_a_daily_limit_gets_the_same_cron_job_without_the_github_token(department, more):
    project = yaml.safe_load((department / "project.yaml").read_text())
    limit = {"daily_limit": {"usd": 5, "time_zone": "America/New_York"}}
    (department / "project.yaml").write_text(yaml.safe_dump(project | limit | more))
    _, values, _ = generate(department)
    assert set(values["schedules"]) == {"often"} and not values["schedules"]["often"]["asksGitHub"]


def test_build_and_push_read_the_registry_from_values(department, monkeypatch):
    monkeypatch.delenv("VD_REGISTRY", raising=False)
    generate(department, "--registry", "ghcr.io/me")
    assert chart.registry_from_values(department) == "ghcr.io/me"


def test_generate_stops_on_validation_errors(department):
    (department / "agents" / "worker.md").unlink()
    result = CliRunner().invoke(app, ["generate", "-p", str(department), "--version", "v1"])
    assert result.exit_code == 1
    assert not (department / "deploy").exists()


def test_queues_match_what_runners_pull(department):
    dept, _ = validate(department)
    names = chart.Names("demo")
    worker = chart.queues(names, "worker", "worker")
    assert [(q.subject, q.consumer) for q in worker] == [(names.tasks("worker"), names.role_consumer("worker"))]
    assert dept.agents["manager"].is_manager


def test_the_reviewer_has_one_copy_and_no_queue(department):
    add_reviewer(department)
    _, values, _ = generate(department)
    reviewer = values["agents"]["reviewer"]
    assert (reviewer["queues"], reviewer["minReplicas"], reviewer["maxReplicas"]) == ([], 1, 1)


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_never_runs_two_reviewers_and_gives_its_app_to_nobody_else(department):
    add_reviewer(department)
    out, _, _ = generate(department)
    docs = render(
        out, "--set", "secrets.external.provider.fake=x", "--set", "secrets.external.others.demo-reviewer-secrets.VD_REVIEWER_APP_KEY=k"
    )
    assert docs["Deployment", "demo-reviewer"]["spec"]["strategy"] == {"type": "Recreate"}
    assert "strategy" not in docs["Deployment", "demo-worker"]["spec"] and ("ScaledObject", "demo-reviewer") not in docs
    pods = [name for kind, name in docs if kind == "Deployment" and "demo-reviewer-secrets" in yaml.safe_dump(docs[kind, name])]
    assert pods == ["demo-reviewer"]


def test_setup_creates_the_role_queues(department, nats_url, database):
    result = CliRunner().invoke(app, ["setup", "-p", str(department), "--nats", nats_url, "--database", database])
    assert result.exit_code == 0, result.output

    async def names() -> set[str]:
        nc = await nats.connect(nats_url)
        found = {c.name for c in await nc.jsm().consumers_info("VD_DEMO_WORK")}
        await nc.close()
        return found

    consumers = asyncio.run(names())
    assert consumers == {"mail-manager", "requests-manager", "role-manager", "role-worker"}
    again = CliRunner().invoke(app, ["setup", "-p", str(department), "--nats", nats_url, "--database", database])
    assert again.exit_code == 0, again.output


def render(out, *args: str) -> dict[tuple[str, str], dict]:
    subprocess.run(["helm", "lint", str(out), *args], check=True)
    rendered = subprocess.run(["helm", "template", "demo", str(out), *args], check=True, capture_output=True, text=True).stdout
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(rendered) if d}


def pod_of(docs: dict, kind: str, name: str) -> dict:
    return docs[kind, name]["spec"]["template"]["spec"]


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_makes_up_the_passwords_and_gives_them_only_as_secrets(department):
    out, _, _ = generate(department)
    docs = render(out, "--set", "postgres.enabled=true")
    made = docs["Secret", "demo-passwords"]
    nats_password, database_password = made["stringData"]["nats"], made["stringData"]["postgres"]
    assert len(nats_password) == len(database_password) == 32 and nats_password != database_password
    assert made["stringData"]["VD_NATS"] == f"nats://vd:{nats_password}@demo-nats:4222"
    assert made["stringData"]["VD_DATABASE"] == f"postgresql://vd:{database_password}@demo-postgres:5432/vd"
    assert made["metadata"]["annotations"] == {"helm.sh/resource-policy": "keep"}
    others = yaml.safe_dump([doc for key, doc in docs.items() if key != ("Secret", "demo-passwords")])
    assert nats_password not in others and database_password not in others
    for name in ("demo-manager", "demo-worker", "demo-desk"):
        pod = pod_of(docs, "Deployment", name)
        assert pod["automountServiceAccountToken"] is False
        [database] = [e["valueFrom"]["secretKeyRef"] for e in pod["containers"][0]["env"] if e["name"] == "VD_DATABASE"]
        assert database == {"name": "demo-passwords", "key": "VD_DATABASE"}
    assert ("StatefulSet", "demo-postgres") not in render(out), "off by default: it would hide the database of an older department"


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_keeps_the_key_of_the_github_app_from_the_agents(department):
    with_event(department)
    out, _, _ = generate(department)
    assert "github" not in yaml.safe_dump(list(render(out).values())).replace("asksGitHub", "").lower().replace("github.com", "")
    docs = render(out, "--set", "githubApp.secret=my-app")
    assert docs["Role", "demo-github-token"]["rules"] == [
        {"apiGroups": [""], "resources": ["secrets"], "resourceNames": ["demo-github-token"], "verbs": ["patch"]}
    ]
    assert [key[1] for key, doc in docs.items() if "my-app" in yaml.safe_dump(doc)] == ["demo-github-token"]
    cron_job = docs["CronJob", "demo-schedule-often"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    for pod in (pod_of(docs, "Deployment", "demo-manager"), pod_of(docs, "Deployment", "demo-worker"), cron_job):
        [container] = pod["containers"]
        assert {"name": "VD_GITHUB_TOKEN_FILE", "value": "/run/github/token"} in container["env"]
        assert "GH_TOKEN" not in [e["name"] for e in container["env"]]
        assert container["volumeMounts"] == [{"name": "github-token", "mountPath": "/run/github", "readOnly": True}]
        assert pod["volumes"] == [{"name": "github-token", "secret": {"secretName": "demo-github-token"}}]


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_renders_the_sample_for_a_local_cluster(department):
    out, _, _ = generate(department)
    docs = render(out, "--values", str(Path(__file__).parent.parent / "samples" / "local-cluster" / "values.yaml"))
    assert pod_of(docs, "Deployment", "demo-worker")["containers"][0]["image"] == "localhost:5001/demo-worker:v1"
    assert docs["ScaledObject", "demo-worker"]["spec"]["maxReplicaCount"] == 3


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_renders_the_chart(department):
    out, _, _ = generate(department, "--registry", "ghcr.io/me")
    subprocess.run(["helm", "lint", str(out)], check=True)
    rendered = subprocess.run(["helm", "template", "demo", str(out)], check=True, capture_output=True, text=True).stdout
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    kinds = sorted((d["kind"], d["metadata"]["name"]) for d in docs)
    assert ("ScaledObject", "demo-worker") in kinds and ("ScaledObject", "demo-manager") not in kinds
    assert ("Deployment", "demo-manager") in kinds and ("StatefulSet", "demo-nats") in kinds
    manager = next(d for d in docs if (d["kind"], d["metadata"]["name"]) == ("Deployment", "demo-manager"))
    env = {e["name"]: e.get("value") or e["valueFrom"]["secretKeyRef"] for e in manager["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env == {"VD_NATS": {"name": "demo-passwords", "key": "VD_NATS"}, "VD_NATS_WAIT": "300", "VD_STOP_WAIT": "1770"}
    secrets = [source["secretRef"]["name"] for source in manager["spec"]["template"]["spec"]["containers"][0]["envFrom"]]
    assert secrets == ["demo-secrets", "demo-manager-secrets"], "its own keys come last, so they win"


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_runs_the_slack_channel_without_the_agents_keys(department):
    with_slack(department)
    out, _, _ = generate(department, "--registry", "ghcr.io/me")
    subprocess.run(["helm", "lint", str(out)], check=True)
    rendered = subprocess.run(["helm", "template", "demo", str(out)], check=True, capture_output=True, text=True).stdout
    [pod] = [d["spec"]["template"]["spec"] for d in yaml.safe_load_all(rendered) if d and d["metadata"]["name"] == "demo-channel-slack"]
    [container] = pod["containers"]
    assert container["image"] == "ghcr.io/me/demo-manager:v1" and container["command"] == ["vd", "slack", "--path", "/dept"]
    assert [e["name"] for e in container["env"]] == ["VD_NATS", "VD_NATS_WAIT", "VD_DATABASE"]
    assert container["envFrom"] == [{"secretRef": {"name": "slack-token"}}]


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_scales_an_ephemeral_manager_and_keeps_an_always_on_worker(department):
    edit_header(department, "manager", "always_on: false")
    edit_header(department, "worker", "always_on: true")
    out, _, _ = generate(department, "--registry", "ghcr.io/me")
    rendered = subprocess.run(["helm", "template", "demo", str(out)], check=True, capture_output=True, text=True).stdout
    docs = {(d["kind"], d["metadata"]["name"]): d["spec"] for d in yaml.safe_load_all(rendered) if d and "spec" in d}
    manager, worker = docs["ScaledObject", "demo-manager"], docs["ScaledObject", "demo-worker"]
    assert (manager["minReplicaCount"], manager["maxReplicaCount"]) == (0, 1)
    assert [t["metadata"]["consumer"] for t in manager["triggers"]] == ["requests-manager", "role-manager", "mail-manager"]
    assert (worker["minReplicaCount"], worker["maxReplicaCount"]) == (1, 3)
    assert "replicas" not in docs["Deployment", "demo-manager"]


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_fills_the_secret_from_a_manager_only_when_asked(department):
    out, _, _ = generate(department, "--registry", "ghcr.io/me")

    def kinds(*args: str) -> dict:
        rendered = subprocess.run(["helm", "template", "demo", str(out), *args], check=True, capture_output=True, text=True).stdout
        return {d["kind"]: d for d in yaml.safe_load_all(rendered) if d}

    assert "ExternalSecret" not in kinds()
    docs = kinds(
        "--set", "secrets.external.provider.gcpsm.projectID=my-project",
        "--set", "secrets.external.keys.ANTHROPIC_API_KEY=anthropic-api-key",
    )  # fmt: skip
    assert docs["SecretStore"]["spec"]["provider"] == {"gcpsm": {"projectID": "my-project"}}
    external = docs["ExternalSecret"]["spec"]
    assert external["target"]["name"] == external["secretStoreRef"]["name"] == "demo-secrets"
    assert external["data"] == [{"secretKey": "ANTHROPIC_API_KEY", "remoteRef": {"key": "anthropic-api-key"}}]


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_keeps_secrets_apart_that_not_every_agent_may_read(department):
    out, _, _ = generate(department, "--registry", "ghcr.io/me")
    external = {
        "provider": {"gcpsm": {"projectID": "p"}},
        "keys": {"GH": "gh"},
        "others": {"demo-github-app": {"VD_GITHUB_APP_KEY": "app-key"}},
    }
    command = ["helm", "template", "demo", str(out), "--set-json", f"secrets.external={json.dumps(external)}"]
    rendered = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    filled = {
        d["metadata"]["name"]: [(one["secretKey"], one["remoteRef"]["key"]) for one in d["spec"]["data"]]
        for d in yaml.safe_load_all(rendered)
        if d and d["kind"] == "ExternalSecret"
    }
    assert filled == {"demo-secrets": [("GH", "gh")], "demo-github-app": [("VD_GITHUB_APP_KEY", "app-key")]}


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_reads_from_a_store_that_the_cluster_has(department):
    """As on a local cluster: samples/local-cluster/bitwarden.sh makes the store."""
    out, _, _ = generate(department)
    values = Path(__file__).parent.parent / "samples" / "local-cluster" / "values.yaml"
    docs = render(out, "--values", str(values), "--set", "githubApp.id=6255848,githubApp.secret=github-app")
    assert not [name for kind, name in docs if kind == "SecretStore"]
    external = docs["ExternalSecret", "demo-secrets"]["spec"]
    assert external["secretStoreRef"] == {"kind": "ClusterSecretStore", "name": "bitwarden"}
    [shared, own] = [one["secretRef"] for one in pod_of(docs, "Deployment", "demo-worker")["containers"][0]["envFrom"]]
    assert not shared["optional"], "a pod waits for a secret that is on its way, and does not start without it"
    assert own["optional"]
    [app] = pod_of(docs, "Deployment", "demo-github-token")["containers"]
    assert {"name": "VD_GITHUB_APP_ID", "value": "6255848"} in app["env"]


@pytest.mark.skipif(not os.environ.get("VD_HELM") or not shutil.which("helm"), reason="set VD_HELM=1 with helm installed")
def test_helm_gives_a_cron_job_the_github_token_only_for_events(department):
    def variables() -> dict[str, list[str]]:
        out, _, _ = generate(department, "--registry", "ghcr.io/me")
        subprocess.run(["helm", "lint", str(out)], check=True)
        rendered = subprocess.run(["helm", "template", "demo", str(out)], check=True, capture_output=True, text=True).stdout
        jobs = [d for d in yaml.safe_load_all(rendered) if d and d["kind"] == "CronJob"]
        containers = {d["metadata"]["name"]: d["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0] for d in jobs}
        assert all(container["command"] == ["vd", "start-due", "--path", "/dept"] for container in containers.values())
        return {name: [variable["name"] for variable in container["env"]] for name, container in containers.items()}

    with_schedule(department, "02:05")
    assert variables() == {"demo-schedule-tidy": ["VD_NATS", "VD_NATS_WAIT", "VD_DATABASE"]}
    with_event(department)
    needed = ["VD_NATS", "VD_NATS_WAIT", "VD_DATABASE", "GH_TOKEN"]
    assert variables() == {"demo-schedule-tidy": needed, "demo-schedule-often": needed}
