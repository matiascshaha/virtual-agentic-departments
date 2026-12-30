#!/bin/sh
# SAMPLE: a small Kubernetes cluster on this machine, for the same chart that runs in the cloud (R16).
# It makes, or starts again, what Terraform makes on Google: a cluster, a registry for the images, and KEDA.
# Run it again at any time, for example after a restart of the computer. It changes nothing that is there.
set -eu

CLUSTER=${CLUSTER:-vd}
REGISTRY=$CLUSTER-registry # its images are at localhost:$PORT, for this machine and for the cluster
PORT=${PORT:-5001}         # as in values.yaml. Not 5000: macOS uses that itself
KEDA_VERSION=2.21.1        # as in samples/terraform
KUBECTL="kubectl --context kind-$CLUSTER"

for tool in docker kind kubectl helm; do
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
echo "Ready. From the department's folder: vd ship --context kind-$CLUSTER --values <this folder>/values.yaml -n <project> --wait"
