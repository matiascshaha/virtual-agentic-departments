#!/bin/sh
# SAMPLE: a small Kubernetes cluster on this machine, for the same chart that runs in the cloud (R16).
# It makes, or starts again, what Terraform makes on Google: a cluster, a registry for the images,
# KEDA and External Secrets.
# Run it again at any time, for example after a restart of the computer. It changes nothing that is there.
set -eu

CLUSTER=${CLUSTER:-vd}
REGISTRY=$CLUSTER-registry # its images are at localhost:$PORT, for this machine and for the cluster
PORT=${PORT:-5001}         # as in values.yaml. Not 5000: macOS uses that itself
KEDA_VERSION=2.21.1        # as in samples/terraform
SECRETS_VERSION=3.0.0      # External Secrets, as in samples/terraform/gcp
KUBECTL="kubectl --context kind-$CLUSTER"

for tool in docker kind kubectl helm openssl; do
  command -v "$tool" >/dev/null || { echo "$tool is not installed (macOS: brew install kind kubectl helm)" >&2; exit 1; }
done

if docker inspect "$REGISTRY" >/dev/null 2>&1; then
  docker start "$REGISTRY" >/dev/null
else
  docker run --detach --restart unless-stopped --name "$REGISTRY" --publish "127.0.0.1:$PORT:5000" registry:3 >/dev/null
fi

if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  docker start "$CLUSTER-control-plane" >/dev/null
else
  before=$(kubectl config current-context 2>/dev/null || true)
  kind create cluster --name "$CLUSTER"
  # kind makes its cluster the current one. Whoever works on another cluster keeps that.
  [ -z "$before" ] || kubectl config use-context "$before" >/dev/null
fi
docker network connect kind "$REGISTRY" 2>/dev/null || true # it is connected already

# In the cluster, localhost is the machine of the cluster itself, so it is told where the registry is.
hosts=/etc/containerd/certs.d/localhost:$PORT
docker exec "$CLUSTER-control-plane" sh -c "mkdir -p $hosts && echo '[host.\"http://$REGISTRY:5000\"]' > $hosts/hosts.toml"

until $KUBECTL get nodes >/dev/null 2>&1; do sleep 2; done
if ! $KUBECTL get crd scaledobjects.keda.sh >/dev/null 2>&1; then
  helm install keda keda --repo https://kedacore.github.io/charts --version "$KEDA_VERSION" \
    --namespace keda --create-namespace --kube-context "kind-$CLUSTER" --wait
fi
if ! $KUBECTL get crd externalsecrets.external-secrets.io >/dev/null 2>&1; then
  # External Secrets reads Bitwarden through a server of its own, which wants a certificate. This one is for this cluster only.
  $KUBECTL create namespace external-secrets --dry-run=client --output yaml | $KUBECTL apply --filename - >/dev/null
  if ! $KUBECTL --namespace external-secrets get secret bitwarden-tls-certs >/dev/null 2>&1; then
    tls=$(mktemp -d)
    trap 'rm -rf "$tls"' EXIT
    printf '[req]\ndistinguished_name=n\nx509_extensions=e\nprompt=no\n[n]\nCN=bitwarden-sdk-server\n[e]\nbasicConstraints=critical,CA:TRUE\n%s\n' \
      "subjectAltName=DNS:bitwarden-sdk-server.external-secrets.svc.cluster.local" >"$tls/openssl.cnf"
    openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$tls/openssl.cnf" -keyout "$tls/key" -out "$tls/crt" 2>/dev/null
    $KUBECTL --namespace external-secrets create secret generic bitwarden-tls-certs \
      --from-file=tls.crt="$tls/crt" --from-file=tls.key="$tls/key" --from-file=ca.crt="$tls/crt" >/dev/null
  fi
  helm install external-secrets external-secrets --repo https://charts.external-secrets.io --version "$SECRETS_VERSION" \
    --set bitwarden-sdk-server.enabled=true --namespace external-secrets --kube-context "kind-$CLUSTER" --wait
fi
# After a restart it says that it is ready about a minute before it accepts anything, so this asks it to.
tries=0
error=$(mktemp)
until printf '%s' '{"apiVersion": "external-secrets.io/v1", "kind": "ClusterSecretStore", "metadata": {"name": "try"},
  "spec": {"provider": {"fake": {"data": [{"key": "a", "value": "b"}]}}}}' |
  $KUBECTL apply --dry-run=server --filename - >/dev/null 2>"$error"; do
  tries=$((tries + 1))
  [ $tries -lt 40 ] || { cat "$error" >&2; exit 1; }
  sleep 3
done
rm -f "$error"
echo "Ready. Once per cluster: bitwarden.sh, for the secrets. Then, from the department's folder: vd ship --context kind-$CLUSTER --values <this folder>/values.yaml -n <project> --wait"
