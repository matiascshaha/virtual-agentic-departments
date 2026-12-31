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
| Agents' keys | a secret manager, or `kubectl` | `kubectl` |
| What differs in the settings | a small file of values | [values.yaml](values.yaml) |

What it does not show: a second machine that takes over when the first one dies, x86 images (on a Mac they are Arm), and a cloud's own
network and rights.

## Start it

You need Docker and three tools. On macOS: `brew install kind kubectl helm`. Give Docker at least 8 GB of memory for a manager and three workers
(Docker Desktop: Settings, Resources; Colima: `colima start --memory 8`).

```sh
samples/local-cluster/up.sh     # a cluster named vd, its registry and KEDA. Also after a restart of the computer
```

Then, once, give the department its keys. `read -s` does not show what you type:

```sh
kubectl config use-context kind-vd
kubectl create namespace <project>
read -s "CLAUDE?Claude key: "; echo; read -s "GH?GitHub token: "; echo
kubectl -n <project> create secret generic <project>-secrets \
  --from-literal=ANTHROPIC_API_KEY="$CLAUDE" --from-literal=GH_TOKEN="$GH"; unset CLAUDE GH
```

For a Claude plan, use `CLAUDE_CODE_OAUTH_TOKEN` in place of `ANTHROPIC_API_KEY`. To work as a GitHub App, leave out `GH_TOKEN` and see
[Secrets](../../README.md#secrets).

Ship the department from its folder, now and after every change. Copy `values.yaml` first if your agents have other names, or your machine
has more memory:

```sh
vd ship --context kind-vd --values <path>/values.yaml -n <project> --wait
```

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
