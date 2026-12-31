#!/bin/sh
# SAMPLE: lets External Secrets on the local cluster read one project of Bitwarden Secrets Manager. Once per cluster, after up.sh.
# What Google's IAM does in samples/terraform/gcp. The one secret that is typed is the access token of a Bitwarden machine account.
#
#   bitwarden.sh <organization id> <project id>     both are in: bws project list
#
# It asks for the token, unless it is in BWS_ACCESS_TOKEN. The token stays in External Secrets' namespace, where no agent runs.
set -eu

CLUSTER=${CLUSTER:-vd}
[ $# -eq 2 ] || { sed -n '5,7s/^# \{0,1\}//p' "$0" >&2; exit 2; }
KUBECTL="kubectl --context kind-$CLUSTER --namespace external-secrets"

if [ -z "${BWS_ACCESS_TOKEN:-}" ]; then
  printf 'Access token of the Bitwarden machine account: ' >&2
  stty -echo
  trap 'stty echo' EXIT
  read -r BWS_ACCESS_TOKEN
  echo >&2
fi

# Server-side, because a plain `apply` also keeps a copy of the token in an annotation.
printf '%s' "$BWS_ACCESS_TOKEN" | $KUBECTL create secret generic bitwarden-access-token --from-file=token=/dev/stdin \
  --dry-run=client --output yaml | $KUBECTL apply --server-side --force-conflicts --filename -

$KUBECTL apply --filename - <<END
apiVersion: external-secrets.io/v1
kind: ClusterSecretStore
metadata:
  name: bitwarden # as in values.yaml
spec:
  provider:
    bitwardensecretsmanager:
      bitwardenServerSDKURL: https://bitwarden-sdk-server.external-secrets.svc.cluster.local:9998
      caProvider: {type: Secret, name: bitwarden-tls-certs, key: ca.crt, namespace: external-secrets}
      auth: {secretRef: {credentials: {name: bitwarden-access-token, key: token, namespace: external-secrets}}}
      organizationID: $1
      projectID: $2
END
$KUBECTL wait --for=condition=Ready clustersecretstore/bitwarden --timeout=60s
echo "Connected. A wrong token or id shows only when a secret is read: kubectl --context kind-$CLUSTER get externalsecrets --all-namespaces"
