# Infrastructure (Terraform) — AWS reference, Indian region only

TODO(decision): cloud vendor. This is the AWS reference implementation (Mumbai `ap-south-1`;
Hyderabad `ap-south-2` for disaster recovery). The same layout maps onto Azure Central India
(AKS, Azure Database for PostgreSQL Flexible Server, Azure Cache for Redis, Key Vault) and
GCP `asia-south1` (GKE, Cloud SQL, Memorystore, Cloud KMS). `var.region` only accepts Indian
regions, so a plan for any other region fails validation.

| Resource | Notes |
|---|---|
| VPC | 3 AZs; private subnets for nodes, DB and Redis; VPC endpoints for ECR, Secrets Manager, KMS, STS, logs, S3; flow logs |
| EKS | Private API endpoint by default; KMS envelope encryption of Secrets; audit logs; IMDSv2 only; VPC CNI network policies on |
| RDS PostgreSQL 16 | Multi-AZ (production); KMS; `rds.force_ssl`, TLS 1.3 minimum; owner password managed in Secrets Manager; PITR 35 days; AWS Backup daily |
| ElastiCache Redis 7 | TLS in transit, KMS at rest, AUTH token in Secrets Manager; multi-AZ (production) |
| ECR | Immutable tags, scan on push, KMS |
| Secrets Manager | Empty shells for application secrets (values set out of band; synced by External Secrets) |
| S3 audit archive | Object Lock (COMPLIANCE mode, `audit_archive_retention_years`), KMS, TLS-only policy |

Not here yet (decisions pending): Kafka (MSK or Strimzi), Keycloak hosting, PgBouncer (in-cluster
Helm chart), vLLM GPU node group, Snowstorm, WAF in front of the ingress load balancer.

```bash
cp environments/production.tfvars.example environments/production.tfvars
cp environments/production.backend.hcl.example environments/production.backend.hcl   # fill in
terraform init -backend-config=environments/production.backend.hcl
terraform plan -var-file=environments/production.tfvars
```

CI runs `terraform fmt -check`, `terraform validate` (no backend) and a Trivy misconfiguration
scan on every change.
