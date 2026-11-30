terraform {
  required_version = ">= 1.9.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # Remote state in the same Indian region, encrypted, with locking. Partial configuration:
  #   terraform init -backend-config=environments/production.backend.hcl
  backend "s3" {}
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      project        = "som-polypharmacy"
      environment    = var.environment
      data_residency = "india"
      data_class     = "phi"
      managed_by     = "terraform"
    }
  }
}
