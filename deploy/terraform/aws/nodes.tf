############################################
# Managed node group (own resources instead of the module's submodule, so desired_size is managed
# and scale_node_group_to_zero / node_count changes actually take effect).
############################################

data "aws_iam_policy_document" "node_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.${data.aws_partition.current.dns_suffix}"]
    }
  }
}

resource "aws_iam_role" "node" {
  name               = "${local.name}-node"
  assume_role_policy = data.aws_iam_policy_document.node_trust.json
}

resource "aws_iam_role_policy_attachment" "node" {
  for_each = toset([
    "AmazonEKSWorkerNodePolicy",
    "AmazonEKS_CNI_Policy",
    "AmazonEC2ContainerRegistryReadOnly",
    "AmazonSSMManagedInstanceCore", # shell access to a node without SSH when debugging
  ])

  role       = aws_iam_role.node.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/${each.key}"
}

# No image_id / user_data: for a managed node group EKS supplies the AL2023 image and the nodeadm bootstrap.
resource "aws_launch_template" "node" {
  name_prefix            = "${local.name}-workers-"
  description            = "Breakwater worker nodes"
  update_default_version = true
  vpc_security_group_ids = [module.eks.node_security_group_id]

  block_device_mappings {
    device_name = "/dev/xvda"

    ebs {
      volume_size           = var.node_disk_size_gb
      volume_type           = "gp3"
      iops                  = 3000
      throughput            = 125
      encrypted             = true
      delete_on_termination = true
    }
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 2          # pods may still reach IMDSv2
  }

  monitoring {
    enabled = false
  }

  dynamic "tag_specifications" {
    for_each = ["instance", "volume", "network-interface"]

    content {
      resource_type = tag_specifications.value
      tags          = merge(local.tags, { Name = "${local.name}-worker" })
    }
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_eks_node_group" "workers" {
  cluster_name           = module.eks.cluster_name
  node_group_name_prefix = "workers-"
  node_role_arn          = aws_iam_role.node.arn
  subnet_ids             = module.vpc.private_subnets

  ami_type       = local.node_ami
  capacity_type  = var.node_capacity_type
  instance_types = local.node_instance_types

  scaling_config {
    min_size     = local.node_min
    max_size     = local.node_max
    desired_size = local.node_desired
  }

  update_config {
    max_unavailable = 1
  }

  launch_template {
    id      = aws_launch_template.node.id
    version = aws_launch_template.node.latest_version
  }

  labels = {
    "breakwater.io/pool" = "workers"
  }

  tags = {
    Name = "${local.name}-worker"
  }

  # module.eks includes the before-compute add-ons (vpc-cni, kube-proxy) and the access configuration.
  depends_on = [
    module.eks,
    aws_iam_role_policy_attachment.node,
  ]

  lifecycle {
    create_before_destroy = true
  }
}

############################################
# Add-ons that need nodes
############################################

locals {
  compute_addons = {
    coredns = {
      role_arn             = null
      configuration_values = null
    }
    aws-ebs-csi-driver = {
      role_arn = null # credentials come from the Pod Identity association (iam.tf)
      # Dynamically provisioned volumes (Prometheus) carry the stack tags, so down.sh can prove none are left.
      configuration_values = jsonencode({
        controller = {
          extraVolumeTags = local.tags
        }
      })
    }
  }
}

data "aws_eks_addon_version" "compute" {
  for_each = local.compute_addons

  addon_name         = each.key
  kubernetes_version = module.eks.cluster_version
  most_recent        = true
}

resource "aws_eks_addon" "compute" {
  for_each = local.compute_addons

  cluster_name  = module.eks.cluster_name
  addon_name    = each.key
  addon_version = data.aws_eks_addon_version.compute[each.key].version

  service_account_role_arn    = each.value.role_arn
  configuration_values        = each.value.configuration_values
  resolve_conflicts_on_create = "OVERWRITE"
  resolve_conflicts_on_update = "OVERWRITE"

  depends_on = [
    aws_eks_node_group.workers,
    aws_iam_role_policy_attachment.ebs_csi,
    aws_eks_pod_identity_association.this, # must exist before the controller pods start
  ]
}
