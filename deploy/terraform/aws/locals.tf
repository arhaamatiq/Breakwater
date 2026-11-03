data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

# Only use AZs that actually offer the node instance type (c6i is missing from some AZs).
data "aws_availability_zones" "available" {
  state = "available"

  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

data "aws_ec2_instance_type_offerings" "node" {
  location_type = "availability-zone"

  filter {
    name   = "instance-type"
    values = [var.node_instance_type]
  }
}

locals {
  name       = var.name
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition

  tags = merge({
    Project     = "breakwater"
    Cluster     = var.name
    Environment = var.environment
    ManagedBy   = "terraform"
  }, var.extra_tags)

  # AZs that exist, need no opt-in and offer the node instance type, in a stable order.
  offered_azs = [for az in data.aws_availability_zones.available.names : az if contains(data.aws_ec2_instance_type_offerings.node.locations, az)]
  azs         = slice(local.offered_azs, 0, min(var.az_count, length(local.offered_azs)))

  # CPU architecture: Graviton families carry a 'g' after the generation number (c6g, m7gd, t4g, im4gn, a1).
  graviton_re     = "^(a1|[a-z]+[0-9]+[a-z]*g[a-z]*)\\."
  node_arch       = var.node_architecture != "auto" ? var.node_architecture : (can(regex(local.graviton_re, var.node_instance_type)) ? "arm64" : "amd64")
  node_ami        = local.node_arch == "arm64" ? "AL2023_ARM_64_STANDARD" : "AL2023_x86_64_STANDARD"
  docker_platform = "linux/${local.node_arch}"

  node_instance_types = var.node_capacity_type == "SPOT" ? distinct(concat([var.node_instance_type], var.spot_additional_instance_types)) : [var.node_instance_type]

  # Scale-to-zero wins over every size variable. (EKS requires max_size >= 1, so max stays 1 at zero.)
  node_desired = var.scale_node_group_to_zero ? 0 : var.node_count
  node_min     = var.scale_node_group_to_zero ? 0 : coalesce(var.node_min_size, var.node_count)
  node_max     = var.scale_node_group_to_zero ? 1 : max(1, coalesce(var.node_max_size, var.node_count))

  bucket_prefix = "${local.name}-${local.account_id}-${var.region}"
}

check "enough_azs" {
  assert {
    condition     = length(local.azs) >= 2
    error_message = "Fewer than 2 availability zones offer ${var.node_instance_type} in ${var.region}. Pick another instance type or region."
  }
}

check "spot_diversification" {
  assert {
    condition     = var.node_capacity_type != "SPOT" || length(local.node_instance_types) >= 3
    error_message = "SPOT works best with at least 3 instance types (spot_additional_instance_types); fewer pools means more interruptions."
  }
}

check "same_architecture" {
  assert {
    condition = alltrue([
      for t in local.node_instance_types :
      can(regex(local.graviton_re, t)) == (local.node_arch == "arm64")
    ])
    error_message = "All node instance types must share one CPU architecture (${local.node_arch}); the single container image is built for ${local.docker_platform}."
  }
}
