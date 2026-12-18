variable "region" {
  description = "AWS region."
  type        = string
  default     = "ap-south-1"
}

variable "project" {
  description = "Name prefix and Project tag for every resource."
  type        = string
  default     = "opspilot"
}

variable "availability_zone" {
  description = "AZ for the public subnet (m7i-flex.large is offered in ap-south-1a/b/c)."
  type        = string
  default     = "ap-south-1a"
}

variable "vpc_cidr" {
  description = "CIDR block of the VPC. Must not overlap k3s_cluster_cidr or k3s_service_cidr."
  type        = string
  default     = "10.42.0.0/16"
}

variable "public_subnet_cidr" {
  description = "CIDR block of the single public subnet."
  type        = string
  default     = "10.42.1.0/24"
}

variable "instance_type" {
  description = "EC2 instance type. m7i-flex.large (2 vCPU, 8 GiB) is the largest free-plan eligible type in ap-south-1."
  type        = string
  default     = "m7i-flex.large"
}

variable "root_volume_size_gb" {
  description = "Size of the encrypted gp3 root volume (the free plan includes 30 GB of EBS)."
  type        = number
  default     = 30
}

variable "k3s_channel" {
  description = "k3s release channel installed by user_data (stable, latest, or a version channel such as v1.37)."
  type        = string
  default     = "stable"
}

# k3s defaults to 10.42.0.0/16 for pods and 10.43.0.0/16 for services. The VPC uses 10.42.0.0/16, and
# its DNS resolver (VPC base + 2 = 10.42.0.2) then becomes a pod address: pods can't resolve
# internet names. Hence explicit, non-overlapping ranges.
variable "k3s_cluster_cidr" {
  description = "Pod network of the k3s cluster (must not overlap vpc_cidr)."
  type        = string
  default     = "10.52.0.0/16"
}

variable "k3s_service_cidr" {
  description = "Service network of the k3s cluster (must not overlap vpc_cidr). Cluster DNS is its .10 address."
  type        = string
  default     = "10.53.0.0/16"
}

variable "helm_version" {
  description = "Helm version installed by user_data."
  type        = string
  default     = "4.3.3"
}

variable "ecr_repositories" {
  description = "ECR repositories to create."
  type        = list(string)
  default     = ["opspilot-orders", "opspilot-agent"]
}

variable "ecr_keep_images" {
  description = "How many images each ECR repository keeps; older ones are expired."
  type        = number
  default     = 5
}

variable "budget_limit_usd" {
  description = "Monthly budget in USD; an email is sent when actual or forecast usage exceeds it."
  type        = number
  default     = 10
}

variable "budget_email" {
  description = "Email address that receives the budget alerts. Set it in terraform.tfvars."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.budget_email))
    error_message = "budget_email must be an email address."
  }
}

variable "enable_github_deploy" {
  description = "Create the GitHub Actions OIDC provider and deploy role (Phase 4, step 3)."
  type        = bool
  default     = true
}

variable "github_repository" {
  description = "GitHub repository (owner/name) allowed to assume the deploy role."
  type        = string
  default     = "navyaya09/opspilot"
}

variable "github_repository_ids" {
  description = <<-EOT
    Numeric GitHub IDs of the repository as "<owner_id>/<repo_id>". GitHub's OIDC tokens now carry
    them in the subject (repo:<owner>@<owner_id>/<name>@<repo_id>:ref:...), so a repository that is
    deleted and re-created under the same name cannot assume the role. Look them up with
      curl -s https://api.github.com/repos/<owner>/<name> | python3 -c 'import json,sys; d=json.load(sys.stdin); print("%s/%s" % (d["owner"]["id"], d["id"]))'
    Set to "" to trust the older name-only subject (repo:<owner>/<name>:ref:...).
  EOT
  type        = string
  default     = "280945375/1502161022"

  validation {
    condition     = var.github_repository_ids == "" || can(regex("^[0-9]+/[0-9]+$", var.github_repository_ids))
    error_message = "github_repository_ids must be \"<owner_id>/<repo_id>\" (numbers) or \"\"."
  }
}

variable "github_branch" {
  description = "Only workflows running on this branch may assume the deploy role."
  type        = string
  default     = "main"
}
