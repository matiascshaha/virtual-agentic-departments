"""samples/local-cluster/secrets.sh, with stand-ins for Bitwarden's command and for kubectl."""

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "samples" / "local-cluster" / "secrets.sh"
KEY = "-----BEGIN KEY-----\nab=c\\d\n-----END KEY-----\n"

pytestmark = pytest.mark.skipif(not shutil.which("jq"), reason="jq not installed")


@pytest.fixture
def run(tmp_path):
    kept = [{"key": "CLAUDE_CODE_OAUTH_TOKEN", "value": "a token"}, {"key": "VD_GITHUB_APP_KEY", "value": KEY}]
    (tmp_path / "kept.json").write_text(json.dumps(kept))
    (tmp_path / "bws").write_text(f"#!/bin/sh\ncat {tmp_path}/kept.json\n")
    (tmp_path / "kubectl").write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/asked\ncat > {tmp_path}/given\n')
    for tool in ("bws", "kubectl"):
        (tmp_path / tool).chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "BWS_ACCESS_TOKEN": "x"}
    return lambda *args: subprocess.run([SCRIPT, *args], env=env, capture_output=True, text=True)


def test_each_secret_of_the_cluster_gets_its_values_from_bitwarden(run, tmp_path):
    done = run("demo", "demo-secrets:CLAUDE_CODE_OAUTH_TOKEN", "demo-github-app:VD_GITHUB_APP_ID=62,VD_GITHUB_APP_KEY")
    assert done.returncode == 0, done.stderr
    secrets = {
        secret["metadata"]["name"]: {name: base64.b64decode(value).decode() for name, value in secret["data"].items()}
        for secret in json.loads((tmp_path / "given").read_text())["items"]
    }
    assert secrets == {
        "demo-secrets": {"CLAUDE_CODE_OAUTH_TOKEN": "a token"},
        "demo-github-app": {"VD_GITHUB_APP_ID": "62", "VD_GITHUB_APP_KEY": KEY},
    }
    asked = (tmp_path / "asked").read_text()
    assert "--context kind-vd --namespace demo apply --server-side" in asked, "a plain apply keeps the values in an annotation"
    assert "a token" not in asked + done.stdout + done.stderr


def test_a_name_that_bitwarden_does_not_have_changes_nothing(run, tmp_path):
    done = run("demo", "demo-secrets:CLAUDE_CODE_OAUTH_TOKEN", "demo-github-app:MISSPELLED")
    assert done.returncode != 0 and "no secret named MISSPELLED" in done.stderr and "a token" not in done.stderr
    assert not (tmp_path / "asked").exists()
