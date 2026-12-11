# Terraform samples (R19)

**These are samples, not part of the library.** Each one creates, in one `terraform apply`,
the infrastructure a virtual department runs on. Copy one, read it, and change it for your
own account. `vd` never runs Terraform. Terraform builds the infrastructure, which rarely
changes. `vd ship` puts the department on it with Helm, which you do whenever an agent changes.

| | [GCP](gcp/) | [AWS](aws/) |
|---|---|---|
| Cluster | GKE Autopilot | EKS in Auto Mode |
| Images | Artifact Registry (one repo) | ECR (one repository per agent) |
| Session bucket (R32) | GCS | S3 |
| Autoscaler | KEDA (Helm) | KEDA (Helm) |
| Agents' keys | Secret Manager, copied in by External Secrets (Helm) | a secret you create with `kubectl` |
| Message bus | NATS inside the cluster, from the department's chart | the same |

Neither sample creates a managed message bus yet. The library has only the NATS bus, so both
use the NATS server the department's chart runs. The Pub/Sub bus (R11) will come later. The
session bucket is created now, but nothing uses it until the session store (R32) is built.

**Cost.** Both run around the clock and bill your account until you destroy them. As a rough
guide, check current prices before you apply:

- **GKE:** the cluster fee is about $73 a month, and the free tier covers one cluster per
  billing account. You also pay for the CPU and memory your pods request.
- **EKS:** the control plane is about $73 a month, plus the EC2 nodes, the Auto Mode fee and
  one NAT gateway (about $33 a month plus data).

## Use

You need [Terraform](https://developer.hashicorp.com/terraform/install) 1.6 or later, or
[OpenTofu](https://opentofu.org) (use `tofu` in place of `terraform`), `kubectl`, `helm` and
Docker. For GCP you also need the `gcloud` CLI signed in, and for AWS the `aws` CLI signed in.

```sh
cd samples/terraform/gcp          # or aws
cp terraform.tfvars.example terraform.tfvars   # then fill it in
terraform init
terraform apply
```

Then connect your own tools to what it made. `terraform output` prints these commands.

```sh
eval "$(terraform output -raw get_credentials)"   # on AWS: update_kubeconfig
eval "$(terraform output -raw docker_login)"
```

**On GCP**, the sample makes an empty Secret Manager secret for each of the agents' keys
(`secrets` in `terraform.tfvars`) and installs External Secrets with read access to them.
Add each value once. Then put the `secrets_values` block under `secrets:` in the
department's `deploy/chart/values.yaml`:

```sh
terraform output add_secret_values    # one command per key; each asks for the value without echoing it
terraform output -raw secrets_values  # the block for values.yaml
```

Terraform never sees the values, so they are not in its state. Your own runs read the same
secret with `gcloud` (see "Secrets" in the main README).

**On AWS**, store the agents' Claude key in the cluster, once. It asks for the key without
echoing it, so it stays out of your shell history:

```sh
kubectl create namespace <project>
read -s "KEY?Anthropic API key: " && kubectl -n <project> create secret generic <project>-secrets \
  --from-literal=ANTHROPIC_API_KEY="$KEY"; unset KEY
```

The key is a Kubernetes Secret, which is base64-encoded, not encrypted. GKE encrypts its
storage at rest by default, and EKS encrypts it with a KMS key managed by AWS. Anyone with
`kubectl` access to that namespace can still read it.

Ship the department from its folder:

```sh
vd ship --registry "$(terraform -chdir=<sample folder> output -raw registry)" \
        --context "$(terraform -chdir=<sample folder> output -raw kube_context)" -n <project> --wait
```

On AWS, add an agent to `agents` in `terraform.tfvars` and apply before you ship it, because
ECR needs a repository for each image.

## Tear down

Remove the department first, so its NATS volume is deleted with it. Then destroy:

```sh
helm uninstall <project> -n <project> --kube-context <kube_context>
kubectl delete pvc --all -n <project> --context <kube_context>
terraform destroy
```

The registry and the bucket are kept if they hold anything, unless you set `force_destroy = true`.
