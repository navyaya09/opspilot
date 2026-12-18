# GitHub Actions -> AWS without stored keys: the workflow exchanges its OIDC token for short-lived
# credentials of this role. Only workflows on var.github_branch of var.github_repository qualify.

locals {
  github_owner = split("/", var.github_repository)[0]
  github_name  = split("/", var.github_repository)[1]
  # e.g. repo:navyaya09@280945375/opspilot@1502161022:ref:refs/heads/main
  github_oidc_subject = (var.github_repository_ids == ""
    ? "repo:${var.github_repository}:ref:refs/heads/${var.github_branch}"
    : "repo:${local.github_owner}@${split("/", var.github_repository_ids)[0]}/${local.github_name}@${split("/", var.github_repository_ids)[1]}:ref:refs/heads/${var.github_branch}"
  )
}

resource "aws_iam_openid_connect_provider" "github" {
  count = var.enable_github_deploy ? 1 : 0

  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_assume" {
  count = var.enable_github_deploy ? 1 : 0

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github[0].arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [local.github_oidc_subject]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  count = var.enable_github_deploy ? 1 : 0

  name                 = "${var.project}-github-deploy"
  description          = "Assumed by GitHub Actions (${var.github_repository}@${var.github_branch}) to build, push and deploy"
  assume_role_policy   = data.aws_iam_policy_document.github_assume[0].json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "github_deploy" {
  count = var.enable_github_deploy ? 1 : 0

  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "EcrPush"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:DescribeImages",
      "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [for repo in aws_ecr_repository.this : repo.arn]
  }

  statement {
    sid       = "UploadDeployBundles"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.deploy.arn}/bundles/*"]
  }

  statement {
    sid     = "DeployViaSsmOnThisInstanceOnly"
    actions = ["ssm:SendCommand"]
    resources = [
      aws_instance.k3s.arn,
      "arn:aws:ssm:${var.region}::document/AWS-RunShellScript",
    ]
  }

  statement {
    sid       = "FindTheNodeByTag"
    actions   = ["ec2:DescribeInstances"] # read-only; does not support resource-level permissions
    resources = ["*"]
  }

  statement {
    sid       = "ReadCommandResults"
    actions   = ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations"]
    resources = ["*"] # these actions do not support resource-level permissions
  }
}

resource "aws_iam_role_policy" "github_deploy" {
  count = var.enable_github_deploy ? 1 : 0

  name   = "${var.project}-github-deploy"
  role   = aws_iam_role.github_deploy[0].id
  policy = data.aws_iam_policy_document.github_deploy[0].json
}
