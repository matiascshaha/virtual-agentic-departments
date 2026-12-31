"""The department on a real Kubernetes cluster, as in the cloud, and what happens when its machines die (R1, R16, R18, R35, R48).

Everything is real but Claude and GitHub: the images, the chart, KEDA, NATS, Postgres, git and Claude Code. It costs nothing.

    samples/local-cluster/up.sh
    VD_CLUSTER=kind-vd uv run pytest tests/cluster -s
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from vdept.cli import app

CONTEXT = os.environ.get("VD_CLUSTER", "")
HERE = Path(__file__).parent
VALUES = HERE.parent.parent / "samples" / "local-cluster" / "values.yaml"
SPACE = "vd-cluster-test"

pytestmark = pytest.mark.skipif(not CONTEXT, reason="set VD_CLUSTER to the kube context of a cluster made with samples/local-cluster")


def kubectl(*args: str, given: str | None = None) -> str:
    command = ["kubectl", "--context", CONTEXT, "--namespace", SPACE, *args]
    done = subprocess.run(command, input=given, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, f"{' '.join(args)}: {done.stderr}"
    return done.stdout


def say(text: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def until(what: str, found: Callable, seconds: float):
    """What ``found`` gives, once it gives something. It may fail while things start."""
    deadline = time.monotonic() + seconds
    while True:
        problem = None
        try:
            if value := found():
                say(what)
                return value
        except (AssertionError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            problem = e
        if time.monotonic() > deadline:
            pytest.fail(f"not in {seconds} seconds: {what}. {problem or ''}\n{kubectl('get', 'pods')}")
        time.sleep(2)


def pods(role: str) -> dict[str, dict]:
    found = json.loads(kubectl("get", "pods", "-l", f"vdept/agent={role}", "-o", "json"))["items"]
    return {pod["metadata"]["name"]: pod for pod in found if "deletionTimestamp" not in pod["metadata"]}


def asked() -> list[dict]:
    script = "import urllib.request as u; print(u.urlopen('http://localhost:8080/asked').read().decode())"
    return json.loads(kubectl("exec", "stand-ins", "--", "python", "-c", script))


def records(query: str) -> list[list[str]]:
    out = kubectl("exec", "demo-postgres-0", "--", "psql", "-U", "vd", "-At", "-F", "|", "-c", f"set search_path to vd_demo; {query}")
    return [line.split("|") for line in out.splitlines() if line != "SET"]


def remove_everything() -> None:
    delete = ["kubectl", "--context", CONTEXT, "delete", "--ignore-not-found"]
    inside = [*delete, "--all", "--namespace", SPACE]
    subprocess.run([*inside, "scaledobjects,deployments,statefulsets", "--wait=false"], check=True, capture_output=True)
    # A worker that is told to stop finishes its task first, and a namespace waits for that.
    subprocess.run([*inside, "pods", "--force", "--grace-period=0"], check=True, capture_output=True)
    subprocess.run([*delete, "namespace", SPACE], check=True, capture_output=True)


@pytest.fixture
def shipped(department):
    """The template department, put on the cluster with `vd ship` as a person does it, next to the stand-ins."""
    project = yaml.safe_load((department / "project.yaml").read_text())
    project["repos"] = [{"name": name, "url": f"git://stand-ins/{name}.git"} for name in ("backend", "shared", "context")]
    (department / "project.yaml").write_text(yaml.safe_dump(project))
    remove_everything()
    subprocess.run(["kubectl", "--context", CONTEXT, "create", "namespace", SPACE], check=True, capture_output=True)
    settings = {
        "ANTHROPIC_API_KEY": "none",
        "ANTHROPIC_BASE_URL": "http://stand-ins",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "ENABLE_TOOL_SEARCH": "false",  # the stand-in calls a tool only when it is listed
    }
    kubectl("create", "secret", "generic", "demo-secrets", *(f"--from-literal={name}={value}" for name, value in settings.items()))
    version = f"test-{int(time.time())}"
    ship = ["ship", "-p", str(department), "--context", CONTEXT, "-n", SPACE, "--values", str(VALUES), "--version", version]
    result = CliRunner().invoke(app, ship)
    assert result.exit_code == 0, result.output
    say("shipped")
    kubectl("create", "configmap", "stand-ins", f"--from-file={HERE / 'stand_ins.py'}")
    kubectl("apply", "-f", "-", given=(HERE / "stand-ins.yaml").read_text().replace("IMAGE", f"localhost:5001/demo-manager:{version}"))
    kubectl("wait", "--for=condition=Ready", "pod/stand-ins", "--timeout=120s")
    kubectl("rollout", "status", "deployment/demo-manager", "--timeout=120s")
    kubectl("rollout", "status", "deployment/demo-desk", "--timeout=120s")
    yield
    if not os.environ.get("VD_KEEP"):
        remove_everything()


@pytest.mark.skipif(not os.environ.get("VD_ESO"), reason="set VD_ESO=1 with External Secrets in the cluster")
def test_external_secrets_fills_the_secrets_that_the_chart_names(department, tmp_path):
    """With the manager that External Secrets has for tests in place of a cloud's."""
    kept = [{"key": "claude", "value": "for all agents"}, {"key": "app-key", "value": "for one pod"}]
    external = {"provider": {"fake": {"data": kept}}, "keys": {"KEY": "claude"}, "others": {"demo-github-app": {"APP_KEY": "app-key"}}}
    out = tmp_path / "chart"
    assert CliRunner().invoke(app, ["generate", "-p", str(department), "--out", str(out), "--registry", "none"]).exit_code == 0
    remove_everything()
    subprocess.run(["kubectl", "--context", CONTEXT, "create", "namespace", SPACE], check=True, capture_output=True)
    template = [
        "helm",
        "template",
        "demo",
        str(out),
        "--show-only",
        "templates/secrets.yaml",
        "--set-json",
        f"secrets.external={json.dumps(external)}",
    ]
    kubectl("apply", "-f", "-", given=subprocess.run(template, check=True, capture_output=True, text=True).stdout)

    def filled(name: str) -> dict[str, str]:
        data = json.loads(kubectl("get", "secret", name, "-o", "json"))["data"]
        return {key: base64.b64decode(value).decode() for key, value in data.items()}

    until("the shared secret is there", lambda: filled("demo-secrets") == {"KEY": "for all agents"}, 60)
    until("the App's key is in a secret of its own", lambda: filled("demo-github-app") == {"APP_KEY": "for one pod"}, 60)
    remove_everything()


def test_work_goes_on_when_a_worker_and_then_every_machine_dies(shipped):
    until("there is nothing to do, so no worker runs", lambda: not pods("worker"), 90)
    sent = kubectl("exec", "deploy/demo-desk", "--", "vd", "ask", "--no-wait", "Build three parts")
    request = re.search(r"req-\w+", sent).group()

    def waiting() -> list[str]:
        """The parts whose worker is in the middle of its task."""
        return sorted({one["part"] for one in asked() if one.get("step") == 4})

    until("three workers are in the middle of their tasks", lambda: waiting() == ["1", "2", "3"], 180)
    before = pods("worker")
    assert len(before) == 3, "each worker has a container of its own"
    machines = dict(records("select machine, id from agents where role = 'worker' and locked_until > now()"))
    assert len(machines) == 3

    # A copy of the files is kept every minute. What is older than that has to survive.
    until("the uncommitted work of all three is saved", lambda: records("select count(*) from unpushed_work") == [["3"]], 90)
    victim = sorted(before)[0]
    kubectl("delete", "pod", victim, "--force", "--grace-period=0")
    say(f"killed {victim}")
    tries = "select tries from tasks t join agents a on a.id = t.agent_id where a.role = 'worker' order by tries"
    until("another copy took over its task", lambda: records(tries) == [["1"], ["1"], ["2"]], 180)
    assert set(before) - {victim} <= set(pods("worker")), "the others did not notice"

    everything = ["demo-postgres-0", "demo-nats-0", *pods("manager"), *pods("worker")]
    kubectl("delete", "pod", *everything, "--force", "--grace-period=0")
    say("killed the database, the bus and every agent")
    kubectl("exec", "stand-ins", "--", "touch", "/tmp/may-finish")

    def is_done() -> bool:
        return records(f"select status from requests where id = '{request}'") == [["done"]]

    until("the request is done", is_done, 420)
    for part in ("1", "2", "3"):
        assert kubectl("exec", "stand-ins", "--", "git", "-C", "/tmp/repos/backend.git", "show", f"main:part-{part}.txt") == "one\ntwo\n"
    first_steps = sorted(one["part"] for one in asked() if one.get("step") == 1)
    assert first_steps == ["1", "2", "3"], "each agent went on with its conversation, and did nothing twice"
    assert not [one for one in asked() if "leaked" in one], "no agent found a password"
    assert request in kubectl("exec", "deploy/demo-desk", "--", "vd", "status")
