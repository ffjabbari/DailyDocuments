# DailyDocuments version 1a (work2): the index table, the API Lambda (reached only through CloudFront behind the website sign-in), the sync
# (hourly, nightly full, and on Refresh), the inbox (a note becomes a document), the morning digest (a dailytask/1 task), and settings.
# Design: Docs/007-requirements.html and Docs/008-data-model.html. Nothing here bills while idle beyond cents.
# The Google client secret and refresh token are SecureString settings created outside Terraform (scripts/google-setup.py and the
# sign-in callback), so they never appear in the Terraform state.
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 5.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.4" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
  backend "s3" {}
}
provider "aws" {
  region  = "us-east-1"
  profile = var.aws_profile
  default_tags {
    tags = {
      "costaware:system" = "dailydocuments"
      "managed-by"       = "terraform"
      "repo"             = "DailyDocuments"
    }
  }
}
data "aws_caller_identity" "me" {}
data "aws_cloudwatch_event_bus" "suite" { name = var.suite_bus_name }
data "aws_dynamodb_table" "notes" { name = var.notes_table }
locals {
  account = data.aws_caller_identity.me.account_id
  ssm     = "arn:aws:ssm:us-east-1:${local.account}:parameter"
  models = [
    "arn:aws:bedrock:*::foundation-model/amazon.nova-lite-v1:0",
    "arn:aws:bedrock:us-east-1:${local.account}:inference-profile/us.amazon.nova-lite-v1:0",
    "arn:aws:bedrock:*::foundation-model/amazon.titan-embed-text-v2:0",
  ]
  lambdas = {
    api    = { handler = "dailydocuments.handlers.api_handler", timeout = 30, memory = 512 }
    sync   = { handler = "dailydocuments.handlers.sync_handler", timeout = 900, memory = 512 }
    inbox  = { handler = "dailydocuments.handlers.inbox_handler", timeout = 120, memory = 512 }
    digest = { handler = "dailydocuments.handlers.digest_handler", timeout = 30, memory = 256 }
  }
}
# ---------- Data: an index of Fred's files (links, titles, a little text, vectors), never the files ----------
resource "aws_dynamodb_table" "index" {
  name         = "dailydocuments"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "PK"
  range_key    = "SK"
  attribute {
    name = "PK"
    type = "S"
  }
  attribute {
    name = "SK"
    type = "S"
  }
  ttl {
    attribute_name = "ttl"
    enabled        = true
  }
  point_in_time_recovery { enabled = true }
  deletion_protection_enabled = true
  tags                        = { "costaware:component" = "data" }
}
# ---------- Settings (Fred changes values in SSM; Terraform only creates them) ----------
resource "aws_ssm_parameter" "setting" {
  for_each = {
    "features/draft/enabled"   = "true"
    "features/ask/enabled"     = "true"
    "features/propose/enabled" = "true"
    "features/export/enabled"  = "true"
    "agent/model"              = "us.amazon.nova-lite-v1:0"
    "agent/embed-model"        = "amazon.titan-embed-text-v2:0"
  }
  name  = "/daily/dailydocuments/${each.key}"
  type  = "String"
  value = each.value
  lifecycle { ignore_changes = [value] }
  tags = { "costaware:component" = "settings" }
}
resource "aws_ssm_parameter" "iu03" {
  name  = "/daily/suite/integrations/IU-03/enabled"
  type  = "String"
  value = "true"
  lifecycle { ignore_changes = [value] }
  tags = { "costaware:component" = "settings" }
}
# ---------- Code ----------
data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../../src"
  output_path = "${path.module}/build/dailydocuments.zip"
  excludes    = [for f in fileset("${path.module}/../../src", "**") : f if length(regexall("(__pycache__|egg-info)", f)) > 0]
}
resource "random_password" "origin" {
  length  = 40
  special = false
}
resource "aws_iam_role" "fn" {
  for_each = local.lambdas
  name     = "dailydocuments-${each.key}"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
  tags = { "costaware:component" = each.key }
}
resource "aws_cloudwatch_log_group" "fn" {
  for_each          = local.lambdas
  name              = "/aws/lambda/dailydocuments-${each.key}"
  retention_in_days = 14
  tags              = { "costaware:component" = each.key }
}
locals {
  logs     = { for k, _ in local.lambdas : k => { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.fn[k].arn}:*" } }
  table_rw = { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:DeleteItem"], Resource = aws_dynamodb_table.index.arn }
  read_set = { Effect = "Allow", Action = ["ssm:GetParametersByPath"], Resource = "${local.ssm}/daily/dailydocuments*" }
  notes_ro = { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:Query"], Resource = data.aws_dynamodb_table.notes.arn }
  bedrock  = { Effect = "Allow", Action = ["bedrock:InvokeModel"], Resource = local.models }
  emit     = { Effect = "Allow", Action = ["events:PutEvents"], Resource = data.aws_cloudwatch_event_bus.suite.arn }
  policies = {
    api = [local.table_rw, local.read_set, local.notes_ro, local.bedrock, local.emit,
      { Effect = "Allow", Action = ["ssm:PutParameter", "ssm:DeleteParameter"], Resource = "${local.ssm}/daily/dailydocuments/secret/google/refresh-token" },
      { Effect = "Allow", Action = ["lambda:InvokeFunction"], Resource = "arn:aws:lambda:us-east-1:${local.account}:function:dailydocuments-sync" },
    ]
    sync = [local.table_rw, local.read_set, local.bedrock]
    inbox = [local.table_rw, local.read_set, local.notes_ro, local.bedrock, local.emit,
      { Effect = "Allow", Action = ["ssm:GetParametersByPath"], Resource = "${local.ssm}/daily/suite/integrations*" },
    ]
    digest = [local.table_rw, local.read_set]
  }
}
resource "aws_iam_role_policy" "fn" {
  for_each = local.lambdas
  name     = "dailydocuments-${each.key}"
  role     = aws_iam_role.fn[each.key].id
  policy   = jsonencode({ Version = "2012-10-17", Statement = concat(local.policies[each.key], [local.logs[each.key]]) })
}
resource "aws_lambda_function" "fn" {
  for_each         = local.lambdas
  function_name    = "dailydocuments-${each.key}"
  role             = aws_iam_role.fn[each.key].arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = each.value.handler
  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  environment {
    variables = merge(
      { TABLE_NAME = aws_dynamodb_table.index.name, NOTES_TABLE = var.notes_table, BUS_NAME = var.suite_bus_name, SYNC_FUNCTION = "dailydocuments-sync" },
      each.key == "api" ? { ORIGIN_SECRET = random_password.origin.result } : {}
    )
  }
  depends_on = [aws_cloudwatch_log_group.fn]
  tags       = merge({ "costaware:component" = each.key }, each.key == "digest" ? module.dailytask.lambda_tags["digest"] : {})
}
# ---------- API: a function URL that only answers CloudFront (it checks the origin secret header) ----------
resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.fn["api"].function_name
  authorization_type = "NONE"
}
resource "terraform_data" "url_invoke" {
  triggers_replace = [aws_lambda_function.fn["api"].arn, aws_lambda_function_url.api.url_id]
  provisioner "local-exec" {
    command     = "env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY AWS_PROFILE=${var.aws_profile} ../../.venv/bin/python ../../scripts/grant-url-invoke.py dailydocuments-api"
    working_dir = path.module
  }
}
# ---------- Sync: hourly (changes) and nightly (also drops trashed files) ----------
resource "aws_iam_role" "scheduler" {
  name = "dailydocuments-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "scheduler.amazonaws.com" }, Action = "sts:AssumeRole",
    Condition = { StringEquals = { "aws:SourceAccount" = local.account } } }]
  })
  tags = { "costaware:component" = "sync" }
}
resource "aws_iam_role_policy" "scheduler" {
  name   = "invoke-sync"
  role   = aws_iam_role.scheduler.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.fn["sync"].arn }] })
}
resource "aws_scheduler_schedule" "sync" {
  for_each                     = { hourly = { expr = "rate(1 hour)", input = "{}" }, nightly = { expr = "cron(15 3 * * ? *)", input = "{\"full\": true}" } }
  name                         = "dailydocuments-sync-${each.key}"
  schedule_expression          = each.value.expr
  schedule_expression_timezone = "America/Chicago"
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.fn["sync"].arn
    role_arn = aws_iam_role.scheduler.arn
    input    = each.value.input
    retry_policy { maximum_retry_attempts = 0 }
  }
}
# ---------- Events in: a note sent from DailyNotes becomes a document (IU-03) ----------
resource "aws_cloudwatch_event_rule" "inbox" {
  name           = "dailydocuments-inbox"
  event_bus_name = var.suite_bus_name
  event_pattern  = jsonencode({ "detail-type" = ["note.promote.requested", "calendar.agenda.requested", "note.copy.requested"], source = ["dailynotes", "dailycalendar"] })
  tags           = { "costaware:component" = "inbox" }
}
resource "aws_cloudwatch_event_target" "inbox" {
  rule           = aws_cloudwatch_event_rule.inbox.name
  event_bus_name = var.suite_bus_name
  arn            = aws_lambda_function.fn["inbox"].arn
}
resource "aws_lambda_permission" "inbox" {
  statement_id  = "suite-bus"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.fn["inbox"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.inbox.arn
}
# ---------- DailyTaskable: the morning review on the Daily Tasks dashboard ----------
module "dailytask" {
  source          = "../modules/dailytaskable" # copy of the DailyTasks dailytaskable module, v1.0.1
  app             = "dailydocuments"
  repo            = "DailyDocuments"
  registry_bucket = var.registry_bucket
  tasks = {
    "digest" = {
      title       = "Documents to look at"
      lambda_name = "dailydocuments-digest"
      when        = { on = ["mac-login", "daily"] }
      timeout     = 30
      keep_days   = 90
    }
  }
}
