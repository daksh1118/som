# SOM Polypharmacy — AWS reference infrastructure (Indian region only).
#
# Network: private subnets for EKS nodes, RDS and Redis; NAT for egress; VPC endpoints so AWS API
# traffic (ECR, Secrets Manager, KMS, S3, STS, logs) never leaves the region over the internet.
# Encryption at rest: customer-managed KMS keys (AES-256) for EKS secrets, RDS, Redis, S3, ECR and
# Secrets Manager. In transit: TLS everywhere (RDS rds.force_ssl, Redis transit encryption, TLS 1.3
# at the ingress).

locals {
  name = "som-${var.environment}"
}

data "aws_caller_identity" "current" {}

# ----------------------------------------------------------------------------- KMS

resource "aws_kms_key" "data" {
  description             = "${local.name}: data at rest (RDS, Redis, S3, Secrets Manager, ECR)"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_alias" "data" {
  name          = "alias/${local.name}-data"
  target_key_id = aws_kms_key.data.key_id
}

resource "aws_kms_key" "eks" {
  description             = "${local.name}: EKS secrets envelope encryption"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

# ----------------------------------------------------------------------------- network

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.16"

  name = local.name
  cidr = var.vpc_cidr
  azs  = var.azs

  private_subnets  = [for i, _ in var.azs : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets   = [for i, _ in var.azs : cidrsubnet(var.vpc_cidr, 8, 200 + i)]
  database_subnets = [for i, _ in var.azs : cidrsubnet(var.vpc_cidr, 8, 210 + i)]

  enable_nat_gateway     = true
  one_nat_gateway_per_az = var.environment == "production"
  enable_dns_hostnames   = true

  create_database_subnet_group       = true
  create_database_subnet_route_table = true

  enable_flow_log                      = true
  create_flow_log_cloudwatch_log_group = true
  create_flow_log_cloudwatch_iam_role  = true
  flow_log_max_aggregation_interval    = 60

  public_subnet_tags  = { "kubernetes.io/role/elb" = 1 }
  private_subnet_tags = { "kubernetes.io/role/internal-elb" = 1 }
}

module "vpc_endpoints" {
  source  = "terraform-aws-modules/vpc/aws//modules/vpc-endpoints"
  version = "~> 5.16"

  vpc_id                     = module.vpc.vpc_id
  create_security_group      = true
  security_group_name_prefix = "${local.name}-vpce-"
  security_group_rules = {
    https_from_vpc = { cidr_blocks = [var.vpc_cidr], description = "HTTPS from the VPC" }
  }

  endpoints = merge(
    { s3 = { service = "s3", service_type = "Gateway", route_table_ids = module.vpc.private_route_table_ids } },
    { for svc in ["ecr.api", "ecr.dkr", "secretsmanager", "kms", "sts", "logs"] :
      replace(svc, ".", "_") => { service = svc, private_dns_enabled = true, subnet_ids = module.vpc.private_subnets }
    }
  )
}

# ----------------------------------------------------------------------------- EKS

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 20.31"

  cluster_name    = local.name
  cluster_version = var.eks_version

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  cluster_endpoint_private_access      = true
  cluster_endpoint_public_access       = length(var.admin_cidrs) > 0
  cluster_endpoint_public_access_cidrs = var.admin_cidrs

  cluster_encryption_config = { resources = ["secrets"], provider_key_arn = aws_kms_key.eks.arn }
  cluster_enabled_log_types = ["api", "audit", "authenticator"]

  enable_irsa = true

  cluster_addons = {
    coredns                = {}
    kube-proxy             = {}
    vpc-cni                = { configuration_values = jsonencode({ enableNetworkPolicy = "true" }) }
    eks-pod-identity-agent = {}
    aws-ebs-csi-driver     = {}
  }

  eks_managed_node_groups = {
    api = {
      instance_types = var.api_node_instance_types
      min_size       = var.api_nodes.min
      max_size       = var.api_nodes.max
      desired_size   = var.api_nodes.desired
      labels         = { "som.health/pool" = "api" }
      # IMDSv2 only
      metadata_options = { http_tokens = "required", http_put_response_hop_limit = 1 }
      block_device_mappings = {
        root = { device_name = "/dev/xvda", ebs = { volume_size = 50, encrypted = true, kms_key_id = aws_kms_key.data.arn } }
      }
    }
    system = {
      instance_types   = ["m7i.large"]
      min_size         = 2
      max_size         = 4
      desired_size     = 2
      labels           = { "som.health/pool" = "system" }
      metadata_options = { http_tokens = "required", http_put_response_hop_limit = 1 }
    }
  }
}

# ----------------------------------------------------------------------------- PostgreSQL

resource "aws_db_parameter_group" "pg" {
  name   = "${local.name}-pg16"
  family = "postgres16"

  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
  parameter {
    name  = "ssl_min_protocol_version"
    value = "TLSv1.3"
  }
  parameter {
    name         = "shared_preload_libraries"
    value        = "pg_stat_statements"
    apply_method = "pending-reboot"
  }
  parameter {
    name = "log_min_duration_statement"
    # statement text can contain identifiers: logs stay inside the encrypted log group
    value = "500"
  }
}

module "rds" {
  source  = "terraform-aws-modules/rds/aws"
  version = "~> 6.10"

  identifier     = local.name
  engine         = "postgres"
  engine_version = "16"
  family         = "postgres16"
  instance_class = var.db_instance_class

  allocated_storage     = var.db_allocated_storage_gb
  max_allocated_storage = var.db_allocated_storage_gb * 4
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.data.arn

  db_name = "som"
  # schema owner (migrations only); app logins are created by migrations
  username = "som_owner"
  # stored in Secrets Manager, rotated
  manage_master_user_password         = true
  master_user_secret_kms_key_id       = aws_kms_key.data.arn
  iam_database_authentication_enabled = true

  multi_az                  = var.environment == "production"
  db_subnet_group_name      = module.vpc.database_subnet_group_name
  vpc_security_group_ids    = [aws_security_group.db.id]
  create_db_parameter_group = false
  parameter_group_name      = aws_db_parameter_group.pg.name

  backup_retention_period          = var.db_backup_retention_days
  deletion_protection              = true
  skip_final_snapshot              = false
  final_snapshot_identifier_prefix = "${local.name}-final"
  copy_tags_to_snapshot            = true
  performance_insights_enabled     = true
  performance_insights_kms_key_id  = aws_kms_key.data.arn
  enabled_cloudwatch_logs_exports  = ["postgresql"]
  auto_minor_version_upgrade       = true
}

resource "aws_security_group" "db" {
  name_prefix = "${local.name}-db-"
  vpc_id      = module.vpc.vpc_id
  description = "PostgreSQL: from EKS nodes only"

  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [module.eks.node_security_group_id]
    description     = "EKS nodes (PgBouncer / agent pods)"
  }
}

# ----------------------------------------------------------------------------- Redis

resource "random_password" "redis_auth" {
  length  = 48
  special = false
}

resource "aws_secretsmanager_secret" "redis_auth" {
  name       = "som/${var.environment}/redis-auth-token"
  kms_key_id = aws_kms_key.data.arn
}

resource "aws_secretsmanager_secret_version" "redis_auth" {
  secret_id     = aws_secretsmanager_secret.redis_auth.id
  secret_string = random_password.redis_auth.result
}

resource "aws_elasticache_subnet_group" "redis" {
  name       = "${local.name}-redis"
  subnet_ids = module.vpc.private_subnets
}

resource "aws_security_group" "redis" {
  name_prefix = "${local.name}-redis-"
  vpc_id      = module.vpc.vpc_id
  description = "Redis: from EKS nodes only"

  ingress {
    from_port       = 6379
    to_port         = 6379
    protocol        = "tcp"
    security_groups = [module.eks.node_security_group_id]
    description     = "EKS nodes"
  }
}

resource "aws_elasticache_replication_group" "redis" {
  replication_group_id       = local.name
  description                = "SOM context cache and idempotency store (no PHI values: keys pseudonymised)"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = var.redis_node_type
  num_cache_clusters         = var.environment == "production" ? 3 : 1
  automatic_failover_enabled = var.environment == "production"
  multi_az_enabled           = var.environment == "production"
  subnet_group_name          = aws_elasticache_subnet_group.redis.name
  security_group_ids         = [aws_security_group.redis.id]
  at_rest_encryption_enabled = true
  kms_key_id                 = aws_kms_key.data.arn
  transit_encryption_enabled = true
  auth_token                 = random_password.redis_auth.result
  snapshot_retention_limit   = 1
}

# ----------------------------------------------------------------------------- images

resource "aws_ecr_repository" "repo" {
  for_each             = toset(["som-polypharmacy", "som-polypharmacy-web"])
  name                 = each.key
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.data.arn
  }
}

# ----------------------------------------------------------------------------- application secrets (values set out of band)

resource "aws_secretsmanager_secret" "app" {
  for_each = toset([
    "database-url", "database-kb-admin-url", "database-owner-url", "database-retention-url", "redis-url",
    "patient-id-hash-key", "fhir-smart-private-key", "cds-clients",
  ])
  name                    = "som/${var.environment}/${each.key}"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = 30
}

# ----------------------------------------------------------------------------- audit archive (WORM)

resource "aws_s3_bucket" "audit_archive" {
  bucket_prefix       = "${local.name}-audit-archive-"
  object_lock_enabled = true
}

resource "aws_s3_bucket_object_lock_configuration" "audit_archive" {
  bucket = aws_s3_bucket.audit_archive.id
  rule {
    default_retention {
      mode  = "COMPLIANCE"
      years = var.audit_archive_retention_years
    }
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "audit_archive" {
  bucket = aws_s3_bucket.audit_archive.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.data.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "audit_archive" {
  bucket                  = aws_s3_bucket.audit_archive.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "audit_archive" {
  bucket = aws_s3_bucket.audit_archive.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_policy" "audit_archive_tls" {
  bucket = aws_s3_bucket.audit_archive.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.audit_archive.arn, "${aws_s3_bucket.audit_archive.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
}

# ----------------------------------------------------------------------------- backups

resource "aws_backup_vault" "this" {
  name        = local.name
  kms_key_arn = aws_kms_key.data.arn
}

resource "aws_backup_plan" "this" {
  name = local.name
  rule {
    rule_name         = "daily"
    target_vault_name = aws_backup_vault.this.name
    # 02:00 IST
    schedule = "cron(30 20 * * ? *)"
    lifecycle {
      cold_storage_after = 30
      # TODO(decision): align with docs/compliance/data-retention.md
      delete_after = 365
    }
  }
}

resource "aws_iam_role" "backup" {
  name_prefix = "${local.name}-backup-"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "backup.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "backup" {
  role       = aws_iam_role.backup.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForBackup"
}

resource "aws_backup_selection" "rds" {
  name         = "${local.name}-rds"
  plan_id      = aws_backup_plan.this.id
  iam_role_arn = aws_iam_role.backup.arn
  resources    = [module.rds.db_instance_arn]
}
