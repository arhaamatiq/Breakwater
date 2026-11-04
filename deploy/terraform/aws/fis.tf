# AWS Fault Injection Service: the failure tests start these templates with
#   aws fis start-experiment --experiment-template-id <id>
# Both target running nodes of this cluster only (instances carry the Cluster tag from the launch template).
# enable_fis = false skips all of it (for accounts whose organization policy denies FIS); the harness then
# kills nodes with ec2 terminate-instances.

data "aws_iam_policy_document" "fis_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["fis.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:fis:${var.region}:${local.account_id}:experiment/*"]
    }
  }
}

data "aws_iam_policy_document" "fis" {
  statement {
    sid       = "DescribeInstances"
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }

  statement {
    sid       = "TerminateOrInterruptClusterNodesOnly"
    actions   = ["ec2:TerminateInstances", "ec2:SendSpotInstanceInterruptions"]
    resources = ["arn:${local.partition}:ec2:${var.region}:${local.account_id}:instance/*"]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Cluster"
      values   = [local.name]
    }
  }
}

resource "aws_iam_role" "fis" {
  count = var.enable_fis ? 1 : 0

  name               = "${local.name}-fis"
  assume_role_policy = data.aws_iam_policy_document.fis_trust.json
}

resource "aws_iam_role_policy" "fis" {
  count = var.enable_fis ? 1 : 0

  name   = "fis-ec2-faults"
  role   = aws_iam_role.fis[0].id
  policy = data.aws_iam_policy_document.fis.json
}

# (a) Hard-kill one random worker node. Works for ON_DEMAND and SPOT.
resource "aws_fis_experiment_template" "terminate_node" {
  count = var.enable_fis ? 1 : 0

  description = "Terminate one random ${local.name} worker node (hard node loss)"
  role_arn    = aws_iam_role.fis[0].arn

  stop_condition {
    source = "none"
  }

  action {
    name      = "terminate-one-node"
    action_id = "aws:ec2:terminate-instances"

    target {
      key   = "Instances"
      value = "one-worker-node"
    }
  }

  target {
    name           = "one-worker-node"
    resource_type  = "aws:ec2:instance"
    selection_mode = "COUNT(1)"

    resource_tag {
      key   = "Cluster"
      value = local.name
    }

    filter {
      path   = "State.Name"
      values = ["running"]
    }
  }

  tags = {
    Name = "${local.name}-terminate-one-node"
  }
}

# (b) Send a spot interruption notice (rebalance + 2-minute warning, then reclaim) to one node.
# Only resolves a target when node_capacity_type = SPOT; on ON_DEMAND the experiment fails with "no targets".
resource "aws_fis_experiment_template" "spot_interruption" {
  count = var.enable_fis ? 1 : 0

  description = "Send a spot interruption notice to one random ${local.name} spot worker node"
  role_arn    = aws_iam_role.fis[0].arn

  stop_condition {
    source = "none"
  }

  action {
    name      = "interrupt-one-spot-node"
    action_id = "aws:ec2:send-spot-instance-interruptions"

    parameter {
      key   = "durationBeforeInterruption"
      value = var.fis_spot_interruption_lead_time
    }

    target {
      key   = "SpotInstances"
      value = "one-spot-node"
    }
  }

  target {
    name           = "one-spot-node"
    resource_type  = "aws:ec2:spot-instance"
    selection_mode = "COUNT(1)"

    resource_tag {
      key   = "Cluster"
      value = local.name
    }

    filter {
      path   = "State.Name"
      values = ["running"]
    }
  }

  tags = {
    Name = "${local.name}-spot-interruption"
  }
}
