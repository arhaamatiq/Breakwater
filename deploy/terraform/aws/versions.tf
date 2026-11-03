terraform {
  required_version = ">= 1.9.0, < 2.0.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # State is local by default (terraform.tfstate next to these files, git-ignored).
  # To keep state in S3 instead, create a bucket + DynamoDB lock table out of band,
  # uncomment this block and run `terraform init -migrate-state`.
  #
  # backend "s3" {
  #   bucket         = "my-tfstate-bucket"
  #   key            = "breakwater/aws/terraform.tfstate"
  #   region         = "us-east-1"
  #   dynamodb_table = "my-tfstate-locks"
  #   encrypt        = true
  # }
}

provider "aws" {
  region = var.region

  # Refuse to run against the wrong account when set (see allowed_account_ids).
  allowed_account_ids = length(var.allowed_account_ids) > 0 ? var.allowed_account_ids : null

  default_tags {
    tags = local.tags
  }
}
