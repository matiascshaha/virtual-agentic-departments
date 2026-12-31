"""Writing a Kubernetes secret from inside the cluster, with the rights of the pod's service account."""

from __future__ import annotations

import base64
import ssl
from dataclasses import dataclass
from pathlib import Path

import aiohttp

ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = "https://kubernetes.default.svc"
TIMEOUT = aiohttp.ClientTimeout(total=30)


@dataclass(frozen=True)
class ClusterSecret:
    """A secret that exists already, in the pod's own namespace. Pods that mount it see a new value within about a minute."""

    name: str
    api: str = API
    account: Path = ACCOUNT

    async def write(self, key: str, value: str) -> None:
        url = f"{self.api}/api/v1/namespaces/{(self.account / 'namespace').read_text()}/secrets/{self.name}"
        headers = {
            "Authorization": f"Bearer {(self.account / 'token').read_text()}",  # read each time: Kubernetes replaces it
            "Content-Type": "application/merge-patch+json",
        }
        body = {"data": {key: base64.b64encode(value.encode()).decode()}}
        trusts = ssl.create_default_context(cafile=self.account / "ca.crt") if self.api.startswith("https") else True
        try:
            async with (
                aiohttp.ClientSession(timeout=TIMEOUT) as session,
                session.patch(url, json=body, headers=headers, ssl=trusts) as answer,
            ):
                if not answer.ok:
                    raise OSError(f"Kubernetes answered {answer.status} to writing the secret {self.name}: {(await answer.text())[:300]}")
        except (aiohttp.ClientError, TimeoutError) as e:
            raise OSError(f"Kubernetes did not answer: {e or type(e).__name__}") from e
