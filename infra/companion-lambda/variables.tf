variable "aws_region" {
  type    = string
  default = "eu-west-2"
}

variable "github_org" {
  type    = string
  default = "helhindi"
}

variable "github_repo" {
  type    = string
  default = "nightscout-autodeploy"
}

variable "cognito_region" {
  type    = string
  default = "eu-west-1"
}

variable "user_pool_id" {
  type    = string
  default = "eu-west-1_ApJki81mc"
}

variable "client_id" {
  type    = string
  default = "2kikgsuvj81kaco3b16k4crfpd"
}

variable "identity_pool_id" {
  type    = string
  default = "eu-west-1:ccdd9a24-47d1-44dc-a80a-5ba28b4b47c6"
}

variable "dynamodb_table" {
  type    = string
  default = "LibVal"
}

variable "companion_email" {
  type    = string
  default = "hussein@elhindi.net"
}

variable "nightscout_endpoint" {
  type    = string
  default = "https://nightscout.elhindi.net"
}

variable "lambda_zip_path" {
  type    = string
  default = "../../lambda/companion/build/function.zip"
}
