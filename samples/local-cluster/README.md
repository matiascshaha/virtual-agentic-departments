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
| Secrets | a secret manager, copied in by External Secrets | the same, from [Bitwarden](#where-the-secrets-are-kept) |
| What differs in the settings | a small file of values | [values.yaml](values.yaml) |

What it does not show: a second machine that takes over when the first one dies, x86 images (on a Mac they are Arm), and a cloud's own
network and rights.

## Start it

You need Docker and three tools. On macOS: `brew install kind kubectl helm`. Give Docker at least 8 GB of memory for a manager and three workers
(Docker Desktop: Settings, Resources; Colima: `colima start --memory 8`).

```sh
samples/local-cluster/up.sh     # a cluster named vd, its registry, KEDA and External Secrets. Also after a restart of the computer
```

Then give the department its [secrets](#where-the-secrets-are-kept), and ship it from its folder. Ship again after every change. Copy `values.yaml`
first if your agents have other names, or your machine has more memory:

```sh
kubectl config use-context kind-vd     # the commands below use the current cluster
vd ship --context kind-vd --values <path>/values.yaml -n <project> --wait
```

## Where the secrets are kept

In a secret manager, as in a cloud, and [External Secrets](https://external-secrets.io) copies them into the cluster the same way. Here the
manager is [Bitwarden Secrets Manager](https://bitwarden.com/products/secrets-manager/). For another one, such as Google's or Vault, make a `ClusterSecretStore` of your own and
name it in `values.yaml`.

1. In Bitwarden, put the secrets in one project, and make a machine account that can read that project and nothing more.
2. Tell the cluster about it, once. It asks for the account's access token, the only secret you ever type. `bws project list` shows both ids:

   ```sh
   samples/local-cluster/bitwarden.sh <organization id> <project id>
   ```
3. In your copy of `values.yaml`, `secrets.external` lists the variables and their names in Bitwarden. `keys` is for all agents. `others` is for what only some pods
   may read: the GitHub App's key, which only the pod that renews the token gets, and Slack's tokens, which only [Slack's pod](../../README.md#slack) gets.

After you change a value in Bitwarden, the cluster has it within an hour. Pods read it when they start: `kubectl -n <project> rollout restart deployment`.
If a pod does not start, `kubectl -n <project> get externalsecrets` says what is missing.

The cluster does not encrypt its copies: whoever can use Docker on this machine can read them. External Secrets calls its support for Bitwarden
[alpha](https://external-secrets.io/latest/introduction/stability-support/).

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
