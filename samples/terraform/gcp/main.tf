# SAMPLE (R19): the GCP infrastructure for a virtual department, in one `terraform apply`.
#
#   - a GKE Autopilot cluster (Google runs the nodes; you pay for what the pods request)
#   - an Artifact Registry Docker repo for the agent images
#   - a GCS bucket for agent sessions (R32; the library does not use it yet)
#   - KEDA, which scales each worker role on its queue (R18)
#
# The department itself is not here: `vd ship` puts it on the cluster with Helm. The message
# bus is the chart's in-cluster NATS until the Pub/Sub bus (R11) is built.

locals {
  registry = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

resource "google_project_service" "apis" {
  for_each = toset([
    "container.googleapis.com",
    "artifactregistry.googleapis.com",
    "storage.googleapis.com",
  ])
  service            = each.value
  disable_on_destroy = false
}

# The nodes run as their own service account, with only what they need: run as GKE nodes
# and pull the department's images.
resource "google_service_account" "nodes" {
  account_id   = "${var.name}-nodes"
  display_name = "GKE nodes for the ${var.name} virtual department"
}

resource "google_project_iam_member" "nodes_default" {
  project = var.project_id
  role    = "roles/container.defaultNodeServiceAccount"
  member  = "serviceAccount:${google_service_account.nodes.email}"
}

resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = var.name
  format        = "DOCKER"
  description   = "Agent images for the ${var.name} virtual department (R17)."

  depends_on = [google_project_service.apis]
}

resource "google_artifact_registry_repository_iam_member" "nodes_pull" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.nodes.email}"
}

resource "google_container_cluster" "this" {
  name                = var.name
  location            = var.region
  enable_autopilot    = true
  deletion_protection = var.deletion_protection

  cluster_autoscaling {
    auto_provisioning_defaults {
      service_account = google_service_account.nodes.email
      oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    }
  }

  depends_on = [google_project_service.apis, google_project_iam_member.nodes_default]
}

resource "google_storage_bucket" "sessions" {
  name                        = "${var.project_id}-${var.name}-sessions"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.force_destroy

  depends_on = [google_project_service.apis]
}

resource "helm_release" "keda" {
  name             = "keda"
  repository       = "https://kedacore.github.io/charts"
  chart            = "keda"
  version          = var.keda_version
  namespace        = "keda"
  create_namespace = true
}
