"""vd deploy and vd ship (R18): install the generated chart with Helm.

A convenience on top of `vd generate`, which stays the canonical step: deploy regenerates the
chart (so its image version matches the images just built), checks the cluster has what the
chart needs, then runs `helm upgrade --install`. It uses the user's own kube context and
Helm; it never handles credentials.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

KEDA_CRD = "scaledobjects.keda.sh"
# What the agents read from the department's secret, and what goes wrong without it.
SECRET_KEYS = {
    "ANTHROPIC_API_KEY": "the agents cannot reach Claude",
    "GH_TOKEN": "the agents cannot clone private repos, push branches or open pull requests",
}
SECRET_KEYS_TEMPLATE = '{{"secret\\n"}}{{range $k, $v := .data}}{{$k}}{{"\\n"}}{{end}}'
KEDA_INSTALL = (
    "helm repo add kedacore https://kedacore.github.io/charts && helm install keda kedacore/keda --namespace keda --create-namespace"
)


class DeployError(Exception):
    pass


Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def run_quiet(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run a command and capture its output: for the cluster checks."""
    return subprocess.run(list(cmd), capture_output=True, text=True, check=False)


def run_streaming(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run a command with its output going to the terminal: for helm itself."""
    return subprocess.run(list(cmd), text=True, check=False)


@dataclass(frozen=True)
class Target:
    """Where to deploy. None means Helm's and kubectl's own default (the current context and its namespace)."""

    namespace: str | None = None
    kube_context: str | None = None


def needs_keda(values: dict[str, Any]) -> bool:
    """The chart has a ScaledObject when KEDA is on and some role can scale (max copies above min)."""
    if not (values.get("keda") or {}).get("enabled"):
        return False
    agents = (values.get("agents") or {}).values()
    return any(int(a.get("maxReplicas", 0)) > int(a.get("minReplicas", 0)) for a in agents)


def _kubectl(target: Target, *args: str, namespaced: bool = False) -> list[str]:
    cmd = ["kubectl"]
    if target.kube_context:
        cmd += ["--context", target.kube_context]
    if namespaced and target.namespace:
        cmd += ["--namespace", target.namespace]
    return cmd + list(args)


def preflight(values: dict[str, Any], target: Target, run: Run | None = None) -> list[str]:
    """Check the cluster before installing. Raises on what would make the install fail; returns warnings."""
    run = run or run_quiet
    if shutil.which("helm") is None:
        raise DeployError(
            "helm is not installed or not on PATH. Install it (https://helm.sh/docs/intro/install/), or run `vd generate` and install the chart yourself."
        )
    if shutil.which("kubectl") is None:
        return ["kubectl is not on PATH, so the cluster was not checked for KEDA or the secrets."]
    warnings = []
    if needs_keda(values):
        found = run(_kubectl(target, "get", "crd", KEDA_CRD, "--ignore-not-found", "--output", "name"))
        if found.returncode != 0:
            raise DeployError(f"Could not reach the cluster: {found.stderr.strip() or 'kubectl failed'}")
        if not found.stdout.strip():
            raise DeployError(
                "KEDA is not installed in this cluster, and roles that scale need it (R18). Install it once:\n"
                f"  {KEDA_INSTALL}\n"
                "Or set keda.enabled: false in values.yaml to run every role at its minReplicas."
            )
    secret = (values.get("secrets") or {}).get("name")
    if secret:
        # Only the key names are read, never the values.
        listed = run(
            _kubectl(
                target, "get", "secret", secret, "--ignore-not-found", "--output", f"go-template={SECRET_KEYS_TEMPLATE}", namespaced=True
            )
        )
        if listed.returncode == 0:
            lines = listed.stdout.split()
            create = " ".join(_kubectl(target, "create", "secret", "generic", secret, namespaced=True))
            if not lines:
                warnings.append(
                    f"Secret {secret!r} is missing, so the agents have no ANTHROPIC_API_KEY or GH_TOKEN. Create it "
                    f"(see the README's 'Secrets' section to keep the values out of your shell history):\n  {create} "
                    "--from-literal=ANTHROPIC_API_KEY=... --from-literal=GH_TOKEN=..."
                )
            else:
                missing = [key for key in SECRET_KEYS if key not in lines[1:]]
                if missing:
                    warnings.append(f"Secret {secret!r} has no {' or '.join(missing)}: {'; '.join(SECRET_KEYS[k] for k in missing)}.")
    return warnings


def helm_command(release: str, chart: Path, target: Target, wait: bool = False, timeout: str = "5m") -> list[str]:
    cmd = ["helm", "upgrade", "--install", release, str(chart)]
    if target.namespace:
        cmd += ["--namespace", target.namespace, "--create-namespace"]
    if target.kube_context:
        cmd += ["--kube-context", target.kube_context]
    if wait:
        cmd += ["--wait", "--timeout", timeout]
    return cmd


def install(release: str, chart: Path, target: Target, wait: bool = False, timeout: str = "5m", run: Run | None = None) -> None:
    run = run or run_streaming
    result = run(helm_command(release, chart, target, wait, timeout))
    if result.returncode != 0:
        raise DeployError(f"helm upgrade --install failed with exit code {result.returncode}.")
