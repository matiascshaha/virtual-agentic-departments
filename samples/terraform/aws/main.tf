# SAMPLE (R19): the AWS infrastructure for a virtual department, in one `terraform apply`.
#
#   - a VPC with one NAT gateway, and an EKS cluster in Auto Mode (AWS runs the nodes and
#     their disks), with a default gp3 storage class for the chart's NATS volume
#   - one ECR repository per agent image
#   - an S3 bucket for agent sessions (R32; the library does not use it yet)
#   - KEDA, which scales each worker role on its queue (R18)
#
# The department itself is not here: `vd ship` puts it on the cluster with Helm. The message
# bus is the chart's in-cluster NATS.

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_caller_identity" "current" {}

locals {
  azs      = slice(data.aws_availability_zones.available.names, 0, 2)
  registry = "${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.region}.amazonaws.com"
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.21"

  name = var.name
  cidr = "10.0.0.0/16"
  azs  = local.azs

  private_subnets = ["10.0.0.0/20", "10.0.16.0/20"]
  public_subnets  = ["10.0.128.0/24", "10.0.129.0/24"]

  enable_nat_gateway = true
  single_nat_gateway = true # one is cheaper; use one per zone for production

  public_subnet_tags  = { "kubernetes.io/role/elb" = 1 }
  private_subnet_tags = { "kubernetes.io/role/internal-elb" = 1 }
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 20.37"

  cluster_name    = var.name
  cluster_version = var.kubernetes_version

  # Your kubectl reaches the API over the internet; the nodes stay in private subnets.
  cluster_endpoint_public_access           = true
  enable_cluster_creator_admin_permissions = true

  cluster_compute_config = {
    enabled    = true
    node_pools = ["general-purpose"]
  }

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets
}

# Auto Mode provisions EBS volumes but makes no storage class; NATS needs a default one.
resource "kubernetes_storage_class_v1" "gp3" {
  metadata {
    name        = "gp3"
    annotations = { "storageclass.kubernetes.io/is-default-class" = "true" }
  }
  storage_provisioner    = "ebs.csi.eks.amazonaws.com"
  volume_binding_mode    = "WaitForFirstConsumer"
  allow_volume_expansion = true
  parameters = {
    type      = "gp3"
    encrypted = "true"
  }
}

resource "aws_ecr_repository" "agents" {
  for_each = toset(var.agents)

  name = "${var.project}-${each.value}"
  # Tags are commits, but a -dirty rebuild reuses its tag, so tags stay mutable.
  image_tag_mutability = "MUTABLE"
  force_delete         = var.force_destroy

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_s3_bucket" "sessions" {
  bucket        = "${var.name}-sessions-${data.aws_caller_identity.current.account_id}"
  force_destroy = var.force_destroy
}

resource "aws_s3_bucket_public_access_block" "sessions" {
  bucket                  = aws_s3_bucket.sessions.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "helm_release" "keda" {
  name             = "keda"
  repository       = "https://kedacore.github.io/charts"
  chart            = "keda"
  version          = var.keda_version
  namespace        = "keda"
  create_namespace = true

  depends_on = [module.eks]
}
