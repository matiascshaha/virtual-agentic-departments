output "registry" {
  description = "Pass to `vd ship --registry`, or set as VD_REGISTRY."
  value       = local.registry
}

output "cluster_name" {
  value = module.eks.cluster_name
}

output "kube_context" {
  description = "The kube context `update_kubeconfig` creates. Pass to `vd ship --context`."
  value       = module.eks.cluster_arn
}

output "update_kubeconfig" {
  description = "Run once, so kubectl, helm and vd can reach the cluster."
  value       = "aws eks update-kubeconfig --name ${module.eks.cluster_name} --region ${var.region}"
}

output "docker_login" {
  description = "Run before `vd push`, so it can push with your own AWS login. The login lasts 12 hours."
  value       = "aws ecr get-login-password --region ${var.region} | docker login --username AWS --password-stdin ${local.registry}"
}

output "sessions_bucket" {
  description = "For the session store (R32), once the library has one."
  value       = aws_s3_bucket.sessions.bucket
}
