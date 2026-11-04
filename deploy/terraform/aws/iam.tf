############################################
# EKS Pod Identity
############################################

# Pods get their IAM roles from the EKS Pod Identity agent (eks.tf add-on) through the associations below.
# No IAM OIDC provider is involved, which matters for accounts whose organization policy denies
# iam:CreateOpenIDConnectProvider (IRSA cannot work there).

locals {
  # role => the service accounts associated with it. Policies are below.
  pod_identity_subjects = {
    ebs-csi = [{ namespace = "kube-system", service_account = "ebs-csi-controller-sa" }]
    # The nightly-audit CronWorkflow (deploy/argo) runs as breakwater-argo and writes state and reports to the
    # artifacts bucket, so it gets the workload role (read/write on both buckets), not the read-mostly argo role.
    workload = [
      { namespace = var.breakwater_namespace, service_account = var.workload_service_account },
      { namespace = var.breakwater_namespace, service_account = "breakwater-argo" },
    ]
    argo = concat(
      [for ns in var.argo_workflow_namespaces : { namespace = ns, service_account = var.argo_workflow_service_account }],
      [{ namespace = var.argo_namespace, service_account = "argo-workflows-server" }],
    )
  }

  pod_identity_associations = merge([
    for role, subjects in local.pod_identity_subjects : {
      for s in subjects : "${role}/${s.namespace}/${s.service_account}" => merge(s, { role = role })
    }
  ]...)
}

data "aws_iam_policy_document" "pod_identity_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole", "sts:TagSession"]

    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# --- EBS CSI driver -------------------------------------------------------

resource "aws_iam_role" "ebs_csi" {
  name               = "${local.name}-ebs-csi"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy_attachment" "ebs_csi" {
  role       = aws_iam_role.ebs_csi.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"
}

# --- Breakwater workloads: least-privilege S3 ------------------------------

locals {
  artifacts_arn = aws_s3_bucket.artifacts.arn
  reports_arn   = aws_s3_bucket.reports.arn
}

# API + workers + schema job share one service account (the chart defines a single serviceAccount), so
# this is the union of what they need: read/write artifacts and read/write audit reports. Nothing else:
# no delete (lifecycle rules expire objects), no bucket administration, no other buckets.
# If the chart ever splits per-component service accounts, split this document the same way:
# workers need only the first two statements.
data "aws_iam_policy_document" "workload" {
  statement {
    sid       = "ListBuckets"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [local.artifacts_arn, local.reports_arn]
  }

  statement {
    sid = "ReadWriteArtifactAndReportObjects"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = ["${local.artifacts_arn}/*", "${local.reports_arn}/*"]
  }
}

# Argo workflows: read artifacts, read/write reports (the reports bucket is also the Argo artifact repository).
data "aws_iam_policy_document" "argo" {
  statement {
    sid       = "ListBuckets"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [local.artifacts_arn, local.reports_arn]
  }

  statement {
    sid       = "ReadArtifactObjects"
    actions   = ["s3:GetObject"]
    resources = ["${local.artifacts_arn}/*"]
  }

  statement {
    sid = "ReadWriteReportObjects"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts",
    ]
    resources = ["${local.reports_arn}/*"]
  }
}

locals {
  workload_policies = {
    workload = data.aws_iam_policy_document.workload.json
    argo     = data.aws_iam_policy_document.argo.json
  }
}

resource "aws_iam_role" "workload" {
  for_each = local.workload_policies

  name               = "${local.name}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
}

resource "aws_iam_role_policy" "workload" {
  for_each = local.workload_policies

  name   = "s3-${each.key}"
  role   = aws_iam_role.workload[each.key].id
  policy = each.value
}

resource "aws_eks_pod_identity_association" "this" {
  for_each = local.pod_identity_associations

  cluster_name    = module.eks.cluster_name
  namespace       = each.value.namespace
  service_account = each.value.service_account
  role_arn        = each.value.role == "ebs-csi" ? aws_iam_role.ebs_csi.arn : aws_iam_role.workload[each.value.role].arn
}
