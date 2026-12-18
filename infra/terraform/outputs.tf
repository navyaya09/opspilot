output "region" {
  value = var.region
}

output "instance_id" {
  description = "The k3s node."
  value       = aws_instance.k3s.id
}

output "ecr_registry" {
  value = local.ecr_registry
}

output "ecr_repository_urls" {
  value = { for name, repo in aws_ecr_repository.this : name => repo.repository_url }
}

output "deploy_bucket" {
  description = "S3 bucket for deploy bundles."
  value       = aws_s3_bucket.deploy.bucket
}

output "ssm_shell_command" {
  description = "Open a shell on the node (no SSH needed)."
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.k3s.id}"
}

output "ssm_port_forward_command" {
  description = "Forward the orders service (NodePort 30080) to localhost:8000. Grafana is 30300, the agent 30880."
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.k3s.id} --document-name AWS-StartPortForwardingSession --parameters '{\"portNumber\":[\"30080\"],\"localPortNumber\":[\"8000\"]}'"
}

output "github_deploy_role_arn" {
  description = "Role assumed by GitHub Actions via OIDC."
  value       = var.enable_github_deploy ? aws_iam_role.github_deploy[0].arn : null
}

output "github_actions_variables" {
  description = "Repository variables to add in GitHub (Settings > Secrets and variables > Actions > Variables). None are secret."
  value = var.enable_github_deploy ? {
    AWS_DEPLOY_ROLE_ARN = aws_iam_role.github_deploy[0].arn
    AWS_REGION          = var.region
    AWS_INSTANCE_ID     = aws_instance.k3s.id
    AWS_DEPLOY_BUCKET   = aws_s3_bucket.deploy.bucket
    ECR_REGISTRY        = local.ecr_registry
  } : null
}
