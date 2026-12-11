"""vd deploy and vd ship (R18): conveniences on top of the canonical steps.

`deploy` regenerates the chart (so it names the version being deployed) and applies it with
`helm upgrade --install`. `ship` runs build, push and deploy at one version. The user's own
kubectl context and registry login are used; the library handles no credentials (R17).
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path


class DeployError(Exception):
    pass


Runner = Callable[[list[str]], None]


def run_helm(args: list[str]) -> None:
    if shutil.which("helm") is None:
        raise DeployError("helm is not installed or not on PATH. Install Helm 3, or apply the chart from `vd generate` your own way.")
    result = subprocess.run(["helm", *args], check=False)
    if result.returncode != 0:
        raise DeployError(f"`helm {' '.join(args[:2])} ...` failed with exit code {result.returncode}.")


def helm_args(release: str, chart: Path, namespace: str | None = None, kube_context: str | None = None, wait: bool = False) -> list[str]:
    """The `helm upgrade --install` command for one department release."""
    args = ["upgrade", "--install", release, str(chart)]
    if namespace:
        args += ["--namespace", namespace, "--create-namespace"]
    if kube_context:
        args += ["--kube-context", kube_context]
    if wait:
        args += ["--wait", "--timeout", "10m"]
    return args


def apply(
    release: str, chart: Path, namespace: str | None = None, kube_context: str | None = None, wait: bool = False, helm: Runner | None = None
) -> None:
    if not (chart / "Chart.yaml").is_file():
        raise DeployError(f"No chart at {chart}. Run `vd generate` first.")
    (helm or run_helm)(helm_args(release, chart, namespace, kube_context, wait))
