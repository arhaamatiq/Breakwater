module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "21.29.0"

  name               = local.name
  kubernetes_version = var.kubernetes_version

  # Also lands in the launch template's instance/volume/ENI tag specifications, so nodes carry the
  # Project/Cluster tags that down.sh uses to prove nothing was left behind.
  tags = local.tags

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  endpoint_private_access      = true
  endpoint_public_access       = var.cluster_endpoint_public_access
  endpoint_public_access_cidrs = var.cluster_endpoint_public_access_cidrs

  # Access entries (API auth mode); the identity that runs terraform is cluster-admin.
  enable_cluster_creator_admin_permissions = true
  access_entries = {
    for arn in var.admin_principal_arns : replace(replace(arn, "/[^a-zA-Z0-9]/", "-"), "/-+/", "-") => {
      principal_arn = arn
      policy_associations = {
        admin = {
          policy_arn   = "arn:${local.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = { type = "cluster" }
        }
      }
    }
  }

  # No customer-managed KMS key: a KMS key can only be scheduled for deletion (7+ days), which would leave a
  # tagged resource behind after teardown. EKS still encrypts etcd at rest with an AWS-owned key.
  create_kms_key    = false
  encryption_config = null

  # EKS Pod Identity (iam.tf) is the one pod-identity mechanism in this stack (S3 roles, EBS CSI). No IRSA:
  # it needs an IAM OIDC provider, which some organization policies deny.
  enable_irsa = false

  enabled_log_types                      = var.cluster_log_types
  cloudwatch_log_group_retention_in_days = var.cluster_log_retention_days

  # Only the add-ons that must exist before nodes join live in the module. CoreDNS and the EBS CSI driver need
  # nodes to become healthy, so they are created after the node group (nodes.tf).
  addons = {
    # Network policy enforcement is switched on in the CNI itself.
    vpc-cni = {
      before_compute = true
      most_recent    = true
      configuration_values = jsonencode({
        enableNetworkPolicy = "true"
      })
    }
    kube-proxy = {
      before_compute = true
      most_recent    = true
    }
    eks-pod-identity-agent = {
      before_compute = true
      most_recent    = true
    }
  }

  # The node group is managed in nodes.tf: the module hard-codes ignore_changes on desired_size, which makes
  # scale_node_group_to_zero (and any resize) unreliable.
  eks_managed_node_groups = {}
}
