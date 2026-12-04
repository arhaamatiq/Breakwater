############################################
# General
############################################

variable "region" {
  description = "AWS region."
  type        = string
  default     = "us-east-1"
}

variable "name" {
  description = "Name prefix for every resource; also the EKS cluster name. Lowercase letters, digits and hyphens."
  type        = string
  default     = "breakwater"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,23}$", var.name))
    error_message = "name must be 2-24 chars: lowercase letters, digits, hyphens, starting with a letter."
  }
}

variable "environment" {
  description = "Environment label used in tags."
  type        = string
  default     = "bench"
}

variable "extra_tags" {
  description = "Additional tags applied to every taggable resource (merged over the defaults)."
  type        = map(string)
  default     = {}
}

variable "allowed_account_ids" {
  description = "If non-empty, the AWS provider refuses to run against any other account. Strongly recommended."
  type        = list(string)
  default     = []
}

############################################
# Network
############################################

variable "vpc_cidr" {
  description = "VPC CIDR (must be a /16; private subnets are /20s, public subnets /24s)."
  type        = string
  default     = "10.42.0.0/16"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0)) && endswith(var.vpc_cidr, "/16")
    error_message = "vpc_cidr must be a valid /16 CIDR block."
  }
}

variable "az_count" {
  description = "Number of availability zones to span (2 or 3). AZs that do not offer the node instance type are skipped."
  type        = number
  default     = 3

  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be 2 or 3."
  }
}

variable "single_nat_gateway" {
  description = "true = one shared NAT gateway (cheapest, single-AZ egress SPOF); false = one NAT gateway per AZ."
  type        = bool
  default     = true
}

############################################
# EKS
############################################

variable "kubernetes_version" {
  description = "EKS Kubernetes version."
  type        = string
  default     = "1.33"
}

variable "cluster_endpoint_public_access" {
  description = "Expose the Kubernetes API endpoint publicly (IAM-authenticated). Needed to run up.sh/down.sh from outside the VPC."
  type        = bool
  default     = true
}

variable "cluster_endpoint_public_access_cidrs" {
  description = "CIDRs allowed to reach the public endpoint. Restrict to your IP (x.x.x.x/32) where possible."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "admin_principal_arns" {
  description = "Extra IAM principals (roles/users) granted cluster-admin through EKS access entries. The identity running terraform is always admin."
  type        = list(string)
  default     = []
}

variable "cluster_log_types" {
  description = "EKS control plane log types shipped to CloudWatch."
  type        = list(string)
  default     = ["api", "audit", "authenticator"]
}

variable "cluster_log_retention_days" {
  description = "Retention of the EKS control plane CloudWatch log group."
  type        = number
  default     = 7
}

############################################
# Managed node group
############################################

variable "node_instance_type" {
  description = "Primary instance type of the managed node group."
  type        = string
  default     = "c6i.2xlarge"
}

variable "spot_additional_instance_types" {
  description = "Extra instance types of similar size, used only when node_capacity_type = SPOT (more pools = fewer interruptions). Must share the CPU architecture of node_instance_type."
  type        = list(string)
  default     = ["c6a.2xlarge", "c5.2xlarge", "c5a.2xlarge", "c7i.2xlarge"]
}

variable "node_capacity_type" {
  description = "ON_DEMAND or SPOT."
  type        = string
  default     = "ON_DEMAND"

  validation {
    condition     = contains(["ON_DEMAND", "SPOT"], var.node_capacity_type)
    error_message = "node_capacity_type must be ON_DEMAND or SPOT."
  }
}

variable "node_count" {
  description = "Number of worker nodes. Sets desired = min = max unless node_min_size / node_max_size are given."
  type        = number
  default     = 6

  validation {
    condition     = var.node_count >= 0
    error_message = "node_count must be >= 0."
  }
}

variable "node_min_size" {
  description = "Override the node group minimum size (default: node_count)."
  type        = number
  default     = null
}

variable "node_max_size" {
  description = "Override the node group maximum size (default: node_count)."
  type        = number
  default     = null
}

variable "scale_node_group_to_zero" {
  description = "Cost control: true sets the node group to 0/0/0. Pods go Pending; RDS, NAT and the EKS control plane keep billing. Flip back to false to restore node_count. Use scripts/aws/scale.sh for an immediate change that does not touch other resources."
  type        = bool
  default     = false
}

variable "node_disk_size_gb" {
  description = "Root volume size (gp3, encrypted) per node. Holds container images and ephemeral trial data."
  type        = number
  default     = 100
}

variable "node_architecture" {
  description = "amd64, arm64 or auto (derived from the instance type family: Graviton families end in g)."
  type        = string
  default     = "auto"

  validation {
    condition     = contains(["auto", "amd64", "arm64"], var.node_architecture)
    error_message = "node_architecture must be auto, amd64 or arm64."
  }
}

############################################
# RDS PostgreSQL
############################################

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
  default     = "db.t4g.medium"
}

variable "db_multi_az" {
  description = "Multi-AZ standby (doubles the instance cost)."
  type        = bool
  default     = false
}

variable "db_engine_version" {
  description = "PostgreSQL engine version prefix. Major 16 is required by the platform."
  type        = string
  default     = "16"
}

variable "db_name" {
  description = "Initial database name."
  type        = string
  default     = "breakwater"
}

variable "db_username" {
  description = "Master username."
  type        = string
  default     = "breakwater"
}

variable "db_allocated_storage_gb" {
  description = "Initial gp3 storage."
  type        = number
  default     = 50
}

variable "db_max_allocated_storage_gb" {
  description = "Storage autoscaling ceiling (0 disables autoscaling)."
  type        = number
  default     = 200
}

variable "db_max_connections" {
  description = "Postgres max_connections (static parameter, applied at creation / next reboot). The RDS default for 4 GiB is ~400."
  type        = number
  default     = 600
}

variable "db_backup_retention_days" {
  description = "Automated backup retention (0 disables backups)."
  type        = number
  default     = 1
}

variable "db_skip_final_snapshot" {
  description = "true = destroy without a final snapshot (default for an ephemeral benchmark stack)."
  type        = bool
  default     = true
}

variable "db_deletion_protection" {
  description = "Block deletion of the DB. Must be false for scripts/aws/down.sh to succeed."
  type        = bool
  default     = false
}

variable "secret_recovery_window_days" {
  description = "Secrets Manager recovery window. 0 = delete immediately, so destroy/apply cycles can reuse the secret name."
  type        = number
  default     = 0
}

############################################
# S3 / ECR
############################################

variable "artifacts_expiration_days" {
  description = "Objects in the artifacts bucket expire after this many days."
  type        = number
  default     = 30
}

variable "reports_noncurrent_expiration_days" {
  description = "Noncurrent versions in the (versioned) reports bucket expire after this many days."
  type        = number
  default     = 90
}

variable "force_destroy_buckets" {
  description = "Allow terraform destroy to empty and delete non-empty buckets (all versions). Set false to protect audit reports; down.sh will then stop at the bucket."
  type        = bool
  default     = true
}

variable "ecr_repository_name" {
  description = "ECR repository for the image. The platform contract names the image <registry>/breakwater:<tag>."
  type        = string
  default     = "breakwater"
}

variable "ecr_keep_images" {
  description = "ECR lifecycle policy: keep the newest N images."
  type        = number
  default     = 30
}

############################################
# Kubernetes identities (IRSA). Must match the service accounts the Helm
# charts create; up.sh passes the resulting role ARNs to the charts.
############################################

variable "breakwater_namespace" {
  description = "Namespace of the Breakwater release (deploy/contract.md)."
  type        = string
  default     = "breakwater"
}

variable "workload_service_account" {
  description = "Service account shared by the Breakwater API, workers and schema job (the chart has one: serviceAccount.name)."
  type        = string
  default     = "breakwater"
}

variable "argo_namespace" {
  description = "Namespace of the Argo Workflows release (deploy/contract.md)."
  type        = string
  default     = "argo"
}

variable "argo_workflow_namespaces" {
  description = "Namespaces whose workflows the Argo controller runs (and where the workflow service account is created)."
  type        = list(string)
  default     = ["argo", "breakwater"]
}

variable "argo_workflow_service_account" {
  description = "Service account the Argo workflow pods run as."
  type        = string
  default     = "argo-workflow"
}

############################################
# FIS (fault injection)
############################################

variable "enable_fis" {
  description = "Create the FIS role and experiment templates. false for accounts whose organization policy denies FIS."
  type        = bool
  default     = true
}

variable "fis_spot_interruption_lead_time" {
  description = "ISO-8601 duration between the spot interruption notice and the actual interruption (min PT2M)."
  type        = string
  default     = "PT2M"
}
