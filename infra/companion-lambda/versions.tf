terraform {
  required_version = ">= 1.8.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }

  backend "s3" {
    bucket       = "elhindi-tfstate-765337712210"
    key          = "nightscout/companion-lambda/terraform.tfstate"
    region       = "eu-west-2"
    use_lockfile = true
  }
}

# Identity provider has no default_tags: feeding caller identity into the
# primary provider's default_tags would cycle.
provider "aws" {
  alias  = "identity"
  region = var.aws_region
}

data "aws_caller_identity" "current" {
  provider = aws.identity
}

locals {
  caller_principal = try(
    regex("^arn:aws:(iam|sts)::[0-9]+:(user|role|assumed-role)/([^/]+)", data.aws_caller_identity.current.arn)[2],
    "unknown"
  )
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "nightscout-autodeploy"
      Component   = "camaps-companion-lambda"
      deployedBy  = local.caller_principal
      deployedVia = "OpenTofu"
      vcs         = "github.com/helhindi/nightscout-autodeploy"
    }
  }
}
