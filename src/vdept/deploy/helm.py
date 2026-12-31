"""vd deploy and vd ship (R18): install the generated chart with Helm.

A convenience on top of `vd generate`, which stays the canonical step: deploy regenerates the
chart (so its image version matches the images just built), checks the cluster has what the
chart needs, then runs `helm upgrade --install`. It uses the user's own kube context and
Helm; it never handles credentials.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

KEDA_CRD = "scaledobjects.keda.sh"
PLAN_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"  # Claude Code signs in with this too, instead of ANTHROPIC_API_KEY
# What the agents read from the department's secret, and what goes wrong without it.
SECRET_KEYS = {
    "ANTHROPIC_API_KEY": "the agents cannot reach Claude",
    "GH_TOKEN": "the agents cannot clone private repos, push branches or open pull requests",
    "VD_DATABASE": "the agents cannot reach Postgres, which keeps their records, and stop at startup",
}
SECRET_KEYS_TEMPLATE = '{{"secret\\n"}}{{range $k, $v := .data}}{{$k}}{{"\\n"}}{{end}}'
KEDA_INSTALL = (
    "helm repo add kedacore https://kedacore.github.io/charts && helm install keda kedacore/keda --namespace keda --create-namespace"
)
ESO_CRD = "externalsecrets.external-secrets.io"
ESO_INSTALL = (
    "helm repo add external-secrets https://charts.external-secrets.io && "
    "helm install external-secrets external-secrets/external-secrets --namespace external-secrets --create-namespace"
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


def never_run(values: dict[str, Any]) -> list[str]:
    """Agents that start at zero copies with KEDA off. With maxReplicas 0 too, the user paused them on purpose."""
    if (values.get("keda") or {}).get("enabled"):
        return []
    agents = (values.get("agents") or {}).items()
    return [name for name, a in agents if int(a.get("minReplicas", 0)) == 0 and int(a.get("maxReplicas", 0)) > 0]


def needed_keys(values: dict[str, Any]) -> list[str]:
    """What the department's secret has to hold. The chart makes the rest itself, when values.yaml says so."""
    made = {
        "VD_DATABASE": (values.get("postgres") or {}).get("enabled"),
        "GH_TOKEN": (values.get("githubApp") or {}).get("secret"),
    }
    return [key for key in SECRET_KEYS if not made.get(key)]


def _missing(needed: Sequence[str], found: Collection[str]) -> list[str]:
    return [key for key in needed if key not in found and not (key == "ANTHROPIC_API_KEY" and PLAN_TOKEN in found)]


def _kubectl(target: Target, *args: str, namespaced: bool = False) -> list[str]:
    cmd = ["kubectl"]
    if target.kube_context:
        cmd += ["--context", target.kube_context]
    if namespaced and target.namespace:
        cmd += ["--namespace", target.namespace]
    return cmd + list(args)


def _has_crd(run: Run, target: Target, crd: str) -> bool:
    found = run(_kubectl(target, "get", "crd", crd, "--ignore-not-found", "--output", "name"))
    if found.returncode != 0:
        raise DeployError(f"Could not reach the cluster: {found.stderr.strip() or 'kubectl failed'}")
    return bool(found.stdout.strip())


def preflight(values: dict[str, Any], target: Target, run: Run | None = None) -> list[str]:
    """Check the cluster before installing. Raises on what would make the install fail; returns warnings."""
    run = run or run_quiet
    if shutil.which("helm") is None:
        raise DeployError(
            "helm is not installed or not on PATH. Install it (https://helm.sh/docs/intro/install/), or run `vd generate` and install the chart yourself."
        )
    if stuck := never_run(values):
        raise DeployError(
            f"KEDA is off in values.yaml (keda.enabled: false), so nothing would ever start {', '.join(stuck)}: minReplicas is 0. "
            "Set minReplicas to at least 1, or turn KEDA on. To pause an agent on purpose, set maxReplicas to 0 too."
        )
    if shutil.which("kubectl") is None:
        return ["kubectl is not on PATH, so the cluster was not checked for KEDA or the secrets."]
    warnings = []
    if needs_keda(values) and not _has_crd(run, target, KEDA_CRD):
        raise DeployError(
            "KEDA is not installed in this cluster, and roles that scale need it (R18). Install it once:\n"
            f"  {KEDA_INSTALL}\n"
            "Or, in values.yaml, set keda.enabled: false and give every agent a minReplicas of at least 1: nothing scales then."
        )
    secrets = values.get("secrets") or {}
    secret = secrets.get("name")
    external = (secrets.get("external") or {}).get("keys") or {}
    others = (secrets.get("external") or {}).get("others") or {}
    if (external or others) and not _has_crd(run, target, ESO_CRD):
        names = ", ".join([secret] * bool(external) + list(others))
        raise DeployError(
            f"values.yaml fills {names} from a secret manager (secrets.external), which needs External Secrets "
            f"in the cluster. Install it once:\n  {ESO_INSTALL}"
        )
    if external:
        # External Secrets creates the secret after the install, so only its key list can be checked.
        missing = _missing(needed_keys(values), external)
        if missing:
            warnings.append(
                f"secrets.external.keys in values.yaml has no {' or '.join(missing)}: {'; '.join(SECRET_KEYS[k] for k in missing)}."
            )
    elif secret:
        # Only the key names are read, never the values.
        listed = run(
            _kubectl(
                target, "get", "secret", secret, "--ignore-not-found", "--output", f"go-template={SECRET_KEYS_TEMPLATE}", namespaced=True
            )
        )
        if listed.returncode == 0:
            lines = listed.stdout.split()
            create = " ".join(_kubectl(target, "create", "secret", "generic", secret, namespaced=True))
            needed = needed_keys(values)
            if not lines:
                warnings.append(
                    f"Secret {secret!r} is missing, so the agents have no {' or '.join(needed)}. Create it "
                    f"(see the README's 'Secrets' section to keep the values out of your shell history):\n  {create} "
                    f"{' '.join(f'--from-literal={key}=...' for key in needed)}\n"
                    "Or fill it from a secret manager with secrets.external in values.yaml."
                )
            else:
                missing = _missing(needed, lines[1:])
                if missing:
                    warnings.append(f"Secret {secret!r} has no {' or '.join(missing)}: {'; '.join(SECRET_KEYS[k] for k in missing)}.")
    app = (values.get("githubApp") or {}).get("secret")
    if app and app not in others:
        found = run(_kubectl(target, "get", "secret", app, "--ignore-not-found", "--output", "name", namespaced=True))
        if found.returncode == 0 and not found.stdout.strip():
            create = " ".join(_kubectl(target, "create", "secret", "generic", app, namespaced=True))
            warnings.append(
                f"Secret {app!r} is missing, so the agents have no GitHub token until you create it:\n  {create} "
                "--from-literal=VD_GITHUB_APP_ID=... --from-file=VD_GITHUB_APP_KEY=<the App's .pem file>"
            )
    for name, channel in (values.get("channels") or {}).items():
        if channel["secret"] in others:
            continue
        found = run(_kubectl(target, "get", "secret", channel["secret"], "--ignore-not-found", "--output", "name", namespaced=True))
        if found.returncode == 0 and not found.stdout.strip():
            create = " ".join(_kubectl(target, "create", "secret", "generic", channel["secret"], namespaced=True))
            warnings.append(
                f"Secret {channel['secret']!r} is missing, so the {name} channel does not start until you create it:\n  {create} "
                "--from-literal=SLACK_BOT_TOKEN=... --from-literal=SLACK_APP_TOKEN=..."
            )
    return warnings


def helm_command(
    release: str, chart: Path, target: Target, wait: bool = False, timeout: str = "5m", values: Sequence[Path] = ()
) -> list[str]:
    cmd = ["helm", "upgrade", "--install", release, str(chart)]
    for file in values:
        cmd += ["--values", str(file)]
    if target.namespace:
        cmd += ["--namespace", target.namespace, "--create-namespace"]
    if target.kube_context:
        cmd += ["--kube-context", target.kube_context]
    if wait:
        cmd += ["--wait", "--timeout", timeout]
    return cmd


def install(
    release: str,
    chart: Path,
    target: Target,
    wait: bool = False,
    timeout: str = "5m",
    values: Sequence[Path] = (),
    run: Run | None = None,
) -> None:
    run = run or run_streaming
    result = run(helm_command(release, chart, target, wait, timeout, values))
    if result.returncode != 0:
        raise DeployError(f"helm upgrade --install failed with exit code {result.returncode}.")
