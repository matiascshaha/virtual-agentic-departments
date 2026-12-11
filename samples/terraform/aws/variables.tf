variable "region" {
  description = "Where the cluster, registry and bucket live."
  type        = string
  default     = "us-east-1"
}

variable "name" {
  description = "Name for the VPC, cluster and bucket (lowercase letters, digits and '-')."
  type        = string
  default     = "vdept"
}

variable "project" {
  description = "The department's project name from project.yaml. Images are <registry>/<project>-<agent> (R17)."
  type        = string
}

variable "agents" {
  description = "The department's agents. ECR needs one repository per image, so add an agent here before you ship it."
  type        = list(string)
  default     = ["manager", "worker"]
}

variable "kubernetes_version" {
  description = "The EKS Kubernetes version. null takes the newest one EKS offers."
  type        = string
  default     = null
}

variable "keda_version" {
  description = "The KEDA Helm chart version. The department's chart scales workers with KEDA (R18)."
  type        = string
  default     = "2.21.1"
}

variable "force_destroy" {
  description = "Let `terraform destroy` delete the image repositories and session bucket even when they are not empty."
  type        = bool
  default     = false
}
