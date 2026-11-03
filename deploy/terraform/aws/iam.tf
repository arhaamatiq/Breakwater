############################################
# IRSA (IAM roles for service accounts)
############################################

locals {
  oidc_provider     = module.eks.oidc_provider # issuer URL without the https:// prefix
  oidc_provider_arn = module.eks.oidc_provider_arn

  # name => who may assume it and what it may do. Policies are below.
  irsa_subjects = {
    ebs-csi  = ["system:serviceaccount:kube-system:ebs-csi-controller-sa"]
    workload = ["system:serviceaccount:${var.breakwater_namespace}:${var.workload_service_account}"]
    argo = concat(
      [for ns in var.argo_workflow_namespaces : "system:serviceaccount:${ns}:${var.argo_workflow_service_account}"],
      ["system:serviceaccount:${var.argo_namespace}:argo-workflows-server"],
    )
  }
}

data "aws_iam_policy_document" "irsa_trust" {
  for_each = local.irsa_subjects

  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.oidc_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_provider}:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_provider}:sub"
      values   = each.value
    }
  }
}

# --- EBS CSI driver -------------------------------------------------------

resource "aws_iam_role" "ebs_csi" {
  name               = "${local.name}-ebs-csi"
  assume_role_policy = data.aws_iam_policy_document.irsa_trust["ebs-csi"].json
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
  irsa_policies = {
    workload = data.aws_iam_policy_document.workload.json
    argo     = data.aws_iam_policy_document.argo.json
  }
}

resource "aws_iam_role" "irsa" {
  for_each = local.irsa_policies

  name               = "${local.name}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.irsa_trust[each.key].json
}

resource "aws_iam_role_policy" "irsa" {
  for_each = local.irsa_policies

  name   = "s3-${each.key}"
  role   = aws_iam_role.irsa[each.key].id
  policy = each.value
}
