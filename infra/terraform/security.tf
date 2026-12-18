# No inbound rules at all: SSH (22) and every other port are closed. Shell access and port
# forwarding go through AWS Systems Manager Session Manager, which only needs outbound HTTPS.

resource "aws_security_group" "k3s" {
  name        = "${var.project}-k3s"
  description = "OpsPilot k3s node: no inbound access, outbound HTTP(S) only"
  vpc_id      = aws_vpc.main.id

  tags = { Name = "${var.project}-k3s" }
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.k3s.id
  description       = "HTTPS: SSM, ECR, S3, container registries, k3s/helm downloads, LLM API"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "http" {
  security_group_id = aws_security_group.k3s.id
  description       = "HTTP: Ubuntu package mirrors"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}

# DNS (VPC resolver) and time sync (169.254.169.123) are link-local services that security
# groups don't filter, so no rules are needed for them.
