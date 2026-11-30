variable "environment" {
  description = "Deployment environment (staging | production)."
  type        = string
  validation {
    condition     = contains(["staging", "production"], var.environment)
    error_message = "environment must be staging or production."
  }
}

variable "region" {
  description = "AWS region. Patient data must stay in India (DPDP Act 2023 / hospital contracts)."
  type        = string
  # Mumbai; ap-south-2 (Hyderabad) for disaster recovery
  default = "ap-south-1"
  validation {
    condition     = contains(["ap-south-1", "ap-south-2"], var.region)
    error_message = "Only Indian regions are allowed (ap-south-1 Mumbai, ap-south-2 Hyderabad)."
  }
}

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "azs" {
  description = "Three availability zones in the region."
  type        = list(string)
  default     = ["ap-south-1a", "ap-south-1b", "ap-south-1c"]
}

variable "eks_version" {
  type    = string
  default = "1.31"
}

variable "api_node_instance_types" {
  description = "Agent API nodes: compute-optimised; one 4-vCPU pod per ~200 checks/s (validate with the staging load test)."
  type        = list(string)
  default     = ["c7i.2xlarge"]
}

variable "api_nodes" {
  type    = object({ min = number, max = number, desired = number })
  default = { min = 3, max = 12, desired = 3 }
}

variable "db_instance_class" {
  type    = string
  default = "db.r7g.xlarge"
}

variable "db_allocated_storage_gb" {
  type    = number
  default = 200
}

variable "db_backup_retention_days" {
  description = "Automated backup retention (point-in-time recovery). Long-term retention: AWS Backup plan below."
  type        = number
  default     = 35
}

variable "redis_node_type" {
  type    = string
  default = "cache.r7g.large"
}

variable "audit_archive_retention_years" {
  description = "WORM retention of exported audit chains (docs/compliance/data-retention.md). TODO(decision): legal review."
  type        = number
  default     = 10
}

variable "admin_cidrs" {
  description = "CIDRs allowed to reach the EKS public API endpoint (empty = private endpoint only)."
  type        = list(string)
  default     = []
}
