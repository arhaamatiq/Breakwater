output "region" {
  value = var.region
}

output "account_id" {
  value = local.account_id
}

output "cluster_name" {
  value = module.eks.cluster_name
}

output "cluster_endpoint" {
  value = module.eks.cluster_endpoint
}

output "kubeconfig_command" {
  description = "Writes/refreshes the kubeconfig context for this cluster."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${module.eks.cluster_name} --alias ${local.name}-aws"
}

output "vpc_id" {
  value = module.vpc.vpc_id
}

output "node_security_group_id" {
  value = module.eks.node_security_group_id
}

output "node_group_name" {
  description = "Managed node group name (for aws eks update-nodegroup-config)."
  value       = aws_eks_node_group.workers.node_group_name
}

output "node_count" {
  description = "Desired node count after apply (0 when scale_node_group_to_zero)."
  value       = local.node_desired
}

output "node_capacity_type" {
  value = var.node_capacity_type
}

output "node_instance_types" {
  value = local.node_instance_types
}

output "node_architecture" {
  value = local.node_arch
}

output "docker_platform" {
  description = "--platform to build the image for."
  value       = local.docker_platform
}

output "ecr_repository_url" {
  description = "Image repository, e.g. 123456789012.dkr.ecr.us-east-1.amazonaws.com/breakwater"
  value       = aws_ecr_repository.breakwater.repository_url
}

output "ecr_registry" {
  description = "ECR registry host (docker login target)."
  value       = split("/", aws_ecr_repository.breakwater.repository_url)[0]
}

output "artifacts_bucket" {
  value = aws_s3_bucket.artifacts.bucket
}

output "reports_bucket" {
  value = aws_s3_bucket.reports.bucket
}

output "workload_role_arn" {
  description = "IAM role for the Breakwater service account (EKS Pod Identity association; no annotation needed)."
  value       = aws_iam_role.workload["workload"].arn
}

output "workload_service_account" {
  value = var.workload_service_account
}

output "argo_role_arn" {
  description = "IAM role for Argo workflow pods and the Argo server (EKS Pod Identity associations)."
  value       = aws_iam_role.workload["argo"].arn
}

output "argo_workflow_namespaces" {
  description = "Comma-separated namespaces for the Argo controller (workflowNamespaces)."
  value       = join(",", var.argo_workflow_namespaces)
}

output "argo_workflow_service_account" {
  value = var.argo_workflow_service_account
}

output "db_endpoint" {
  value = aws_db_instance.this.endpoint
}

output "db_identifier" {
  value = aws_db_instance.this.identifier
}

output "db_secret_arn" {
  description = "Secrets Manager secret holding {username,password,host,port,dbname,dsn}."
  value       = aws_secretsmanager_secret.db.arn
}

output "db_dsn" {
  description = "PostgreSQL DSN for BW_DSN (contains the master password)."
  value       = local.db_dsn
  sensitive   = true
}

output "fis_role_arn" {
  value = try(aws_iam_role.fis[0].arn, "")
}

output "fis_terminate_node_template_id" {
  description = "aws fis start-experiment --experiment-template-id <this>: kill one random worker node."
  value       = try(aws_fis_experiment_template.terminate_node[0].id, "")
}

output "fis_spot_interruption_template_id" {
  description = "Spot interruption notice to one random worker node (needs node_capacity_type = SPOT)."
  value       = try(aws_fis_experiment_template.spot_interruption[0].id, "")
}
