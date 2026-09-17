output "lambda_name" {
  value = aws_lambda_function.companion.function_name
}

output "lambda_arn" {
  value = aws_lambda_function.companion.arn
}

output "secret_arn" {
  value = aws_secretsmanager_secret.companion.arn
}

output "github_actions_role_arn" {
  value = aws_iam_role.github.arn
}

output "schedule" {
  value = aws_cloudwatch_event_rule.every_minute.schedule_expression
}
