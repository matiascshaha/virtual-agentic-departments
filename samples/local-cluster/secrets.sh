#!/bin/sh
# SAMPLE: fills the secrets of a department on the local cluster from Bitwarden Secrets Manager, where they are kept.
# Run it once, and again after a value changed there. No value is shown, or written to a file. In a cloud, External Secrets does this.
#
#   secrets.sh <namespace> <secret in the cluster>:<variable>,<variable>... [<another secret>:...]
#
# A variable is the name of a secret in Bitwarden. `NAME=value` is written as it is, for what is not secret, such as an App's ID.
# The access token of a Bitwarden machine account is in BWS_ACCESS_TOKEN. BWS_PROJECT_ID limits it to one project.
set -eu

CONTEXT=${CONTEXT:-kind-vd}

[ $# -ge 2 ] || { sed -n '5,8s/^# \{0,1\}//p' "$0" >&2; exit 2; }
[ -n "${BWS_ACCESS_TOKEN:-}" ] || { echo "BWS_ACCESS_TOKEN is not set" >&2; exit 1; }
for tool in bws jq kubectl; do
  command -v "$tool" >/dev/null || { echo "$tool is not installed" >&2; exit 1; }
done

namespace=$1
shift
kept=$(bws secret list ${BWS_PROJECT_ID:+"$BWS_PROJECT_ID"} --output json --color no)

# Everything is looked up first, so a name that is missing changes nothing.
secrets=$(printf '%s' "$kept" | jq --compact-output '
  map({(.key): .value}) | add // {} | . as $kept
  | [$ARGS.positional[] | capture("^(?<name>[^:]+):(?<variables>.+)$") // error("not <secret>:<variable>,...: \(.)")
     | {apiVersion: "v1", kind: "Secret", metadata: {name}, type: "Opaque",
        data: (.variables | split(",") | map(
          if contains("=") then {(split("=")[0]): (split("=")[1:] | join("="))}
          else {(.): ($kept[.] // error("Bitwarden has no secret named \(.) that this machine account can read"))} end
          | map_values(@base64)) | add)}]
  | {apiVersion: "v1", kind: "List", items: .}' --args -- "$@")

# Server-side, because a plain `apply` also keeps a copy of the values in an annotation.
printf '%s' "$secrets" | kubectl --context "$CONTEXT" --namespace "$namespace" apply --server-side --force-conflicts --filename -
echo "Agents that run already get them after: kubectl --context $CONTEXT -n $namespace rollout restart deployment"
