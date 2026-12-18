# Latest Ubuntu 24.04 LTS (amd64, gp3) AMI, published by Canonical as a public SSM parameter.
data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

locals {
  ecr_registry = "${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.region}.amazonaws.com"
}

resource "aws_instance" "k3s" {
  ami                    = nonsensitive(data.aws_ssm_parameter.ubuntu.value)
  instance_type          = var.instance_type
  subnet_id              = aws_subnet.public.id
  vpc_security_group_ids = [aws_security_group.k3s.id]
  iam_instance_profile   = aws_iam_instance_profile.node.name
  monitoring             = false # detailed monitoring is billed; basic 5-minute metrics are free

  # No key pair: there is no SSH access. Use `aws ssm start-session` instead.

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # pods (one hop further) can't reach the instance role
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_size_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    region           = var.region
    registry         = local.ecr_registry
    k3s_channel      = var.k3s_channel
    k3s_cluster_cidr = var.k3s_cluster_cidr
    k3s_service_cidr = var.k3s_service_cidr
    helm_version     = var.helm_version
  })
  # user_data only runs on first boot, so a changed bootstrap needs a new instance.
  user_data_replace_on_change = true

  tags = { Name = "${var.project}-k3s" }

  lifecycle {
    # A newer Ubuntu AMI must not replace the running server.
    ignore_changes = [ami]
  }
}
