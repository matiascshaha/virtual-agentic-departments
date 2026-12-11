variable "project_id" {
  description = "The GCP project to create everything in. It must have billing turned on."
  type        = string
}

variable "region" {
  description = "Where the cluster, registry and bucket live."
  type        = string
  default     = "us-central1"
}

variable "name" {
  description = "Name for the cluster, registry and service account (lowercase letters, digits and '-')."
  type        = string
  default     = "vdept"
}

variable "keda_version" {
  description = "The KEDA Helm chart version. The department's chart scales workers with KEDA (R18)."
  type        = string
  default     = "2.21.1"
}

variable "deletion_protection" {
  description = "Stop `terraform destroy` from deleting the cluster. Off here, so the sample is easy to tear down."
  type        = bool
  default     = false
}

variable "force_destroy" {
  description = "Let `terraform destroy` delete the session bucket even when it holds sessions."
  type        = bool
  default     = false
}

variable "secrets" {
  description = "The agents' secrets: each environment variable they read, and the Secret Manager secret that holds it."
  type        = map(string)
  default = {
    ANTHROPIC_API_KEY = "anthropic-api-key"
  }
}

variable "external_secrets_version" {
  description = "The External Secrets Helm chart version. It copies the secrets into the cluster."
  type        = string
  default     = "2.15.0"
}
