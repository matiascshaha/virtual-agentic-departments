# The department on a cluster on your own machine

**This is a sample, not part of the library.** It runs the department on one machine the way it runs in a cloud: the same images, the
same Helm chart, a container for each worker, passwords, and Postgres and NATS on disks that outlive their containers. So what
breaks there breaks here first. It costs nothing but the machine's memory, and Claude.

| | In a cloud | Here |
| --- | --- | --- |
| Cluster | GKE or EKS, from the [Terraform samples](../terraform/) | [kind](https://kind.sigs.k8s.io), in Docker: one machine |
| Images | the cloud's registry | a registry in Docker, at `localhost:5001` |
| Autoscaler | KEDA | KEDA |
| Postgres | in the cluster, or a managed one with backups | in the cluster, no backups |
| Secrets | a secret manager, copied in by External Secrets | a secret manager, copied in by [secrets.sh](secrets.sh) |
| What differs in the settings | a small file of values | [values.yaml](values.yaml) |

What it does not show: a second machine that takes over when the first one dies, x86 images (on a Mac they are Arm), and a cloud's own
network and rights.

## Start it

You need Docker and three tools. On macOS: `brew install kind kubectl helm`. Give Docker at least 8 GB of memory for a manager and three workers
(Docker Desktop: Settings, Resources; Colima: `colima start --memory 8`).

```sh
samples/local-cluster/up.sh     # a cluster named vd, its registry and KEDA. Also after a restart of the computer
```

Then give the department its [secrets](#where-the-secrets-are-kept), and ship it from its folder. Ship again after every change. Copy `values.yaml`
first if your agents have other names, or your machine has more memory:

```sh
kubectl config use-context kind-vd     # the commands below use the current cluster
vd ship --context kind-vd --values <path>/values.yaml -n <project> --wait
```

## Where the secrets are kept

In a secret manager, as in a cloud. The cluster only has a copy. `secrets.sh` makes it from
[Bitwarden Secrets Manager](https://bitwarden.com/help/secrets-manager-cli/), and needs its command `bws` and `jq`:

```sh
kubectl create namespace <project>
read -s "BWS_ACCESS_TOKEN?Access token of a Bitwarden machine account: "; echo; export BWS_ACCESS_TOKEN
samples/local-cluster/secrets.sh <project> \
  <project>-secrets:CLAUDE_CODE_OAUTH_TOKEN \
  <project>-github-app:VD_GITHUB_APP_ID=<the App's ID>,VD_GITHUB_APP_KEY \
  slack-token:SLACK_BOT_TOKEN,SLACK_APP_TOKEN
unset BWS_ACCESS_TOKEN
```

Each line is a secret in the cluster and the names of its values in Bitwarden. They are apart because not every pod may read all of them: agents get the first,
only the pod that renews the GitHub token gets the second (`githubApp.secret` in the values), and only [Slack's pod](../../README.md#slack) the third. Leave
out what you do not use. The machine account needs to read that Bitwarden project, and nothing more.

After you change a value in Bitwarden, run it again, then `kubectl -n <project> rollout restart deployment`.

Another place to keep them works too: what counts is the secrets in the cluster, and `kubectl create secret` makes them as well
([Secrets](../../README.md#secrets)). External Secrets, which a cloud uses, can read Bitwarden, but needs another server with a certificate in the cluster, and a
copy of the access token. For one machine the script does the same with less. The cluster does not encrypt its copy: whoever can use Docker on this machine can
read it.

## Use it

```sh
kubectl -n <project> exec -it deploy/<project>-desk -- vd ask "Add a /health endpoint"
kubectl -n <project> exec deploy/<project>-desk -- vd status
kubectl -n <project> port-forward deploy/<project>-desk 4280      # the live page, at http://localhost:4280
kubectl -n <project> get pods                                     # who is running
kubectl -n <project> logs deploy/<project>-manager -f
```

Try to break it: `kubectl -n <project> delete pod <a worker> --force` in the middle of a task. Another copy goes on with the same conversation and
files, at most a minute old.

Workers start when there is work, and an idle one stays for `cooldownSeconds` in the chart's `values.yaml`, 30 minutes at first. That is expected.
The empty cluster takes about 0.8 GB of memory, and about 5 GB of disk.

## Stop it

- **For now:** `docker stop vd-control-plane`. `up.sh` starts it again, and the agents go on where they were.
- **For good:** `kind delete cluster --name vd && docker rm -f vd-registry`. **This deletes the records, the agents' conversations and
  unpushed work.** What is on GitHub stays.
