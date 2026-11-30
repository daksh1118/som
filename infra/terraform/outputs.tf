output "cluster_name" {
  value = module.eks.cluster_name
}

output "cluster_endpoint" {
  value = module.eks.cluster_endpoint
}

output "db_endpoint" {
  value = module.rds.db_instance_endpoint
}

output "db_master_secret_arn" {
  description = "Owner credentials (migrations). Application logins are created separately (som_app, som_kb_admin)."
  value       = module.rds.db_instance_master_user_secret_arn
}

output "redis_primary_endpoint" {
  value = aws_elasticache_replication_group.redis.primary_endpoint_address
}

output "ecr_repositories" {
  value = { for k, r in aws_ecr_repository.repo : k => r.repository_url }
}

output "audit_archive_bucket" {
  value = aws_s3_bucket.audit_archive.bucket
}

output "kms_data_key_arn" {
  value = aws_kms_key.data.arn
}
