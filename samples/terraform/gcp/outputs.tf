output "registry" {
  description = "Pass to `vd ship --registry`, or set as VD_REGISTRY."
  value       = local.registry
}

output "cluster_name" {
  value = google_container_cluster.this.name
}

output "kube_context" {
  description = "The kube context `get_credentials` creates. Pass to `vd ship --context`."
  value       = "gke_${var.project_id}_${var.region}_${google_container_cluster.this.name}"
}

output "get_credentials" {
  description = "Run once, so kubectl, helm and vd can reach the cluster."
  value       = "gcloud container clusters get-credentials ${google_container_cluster.this.name} --region ${var.region} --project ${var.project_id}"
}

output "docker_login" {
  description = "Run once, so `vd push` can push with your own Google login."
  value       = "gcloud auth configure-docker ${var.region}-docker.pkg.dev"
}

output "sessions_bucket" {
  description = "For the session store (R32), once the library has one."
  value       = google_storage_bucket.sessions.name
}
