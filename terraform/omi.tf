# ---------------------------------------------------------------------------
# Omi wearable: second Knowledge Base data source
#
# The Omi webhook bucket (managed by the omi-server repo) lives in another
# region, and a Bedrock data source must be in the KB's region. So:
#
#   Omi bucket (var.omi_source_region)
#     events/memory/, events/day_summary/  --S3 event-->  omi-convert Lambda
#   omi-convert Lambda (same region as the Omi bucket)
#     writes Markdown + .metadata.json  -->  Omi KB bucket (var.aws_region)
#   Omi KB bucket  --S3 event (*.md)-->  auto-sync Lambda  -->  ingestion job
#
# First run: invoke the converter once with {"backfill": true} to convert every
# existing event plus the Omi account export (export/memories, action_items,
# chat_messages). See README "Omi wearable".
#
# This stack owns the Omi bucket's S3 event notification. omi-server must not
# define another aws_s3_bucket_notification for that bucket (S3 keeps only one).
# ---------------------------------------------------------------------------
locals {
  omi_enabled     = var.enable_knowledge_base && var.omi_source_bucket != ""
  omi_kb_bucket   = "${var.project_name}-omi-${local.account_id}"
  omi_source_arn  = "arn:${local.partition}:s3:::${var.omi_source_bucket}"
  omi_event_paths = ["events/memory/", "events/day_summary/"]
}

provider "aws" {
  alias  = "omi"
  region = var.omi_source_region
  default_tags {
    tags = {
      Project     = var.project_name
      Environment = var.environment
      ManagedBy   = "Terraform"
      Repository  = "familIA"
    }
  }
}

# ----- Omi KB bucket (same lockdown as the docs bucket) -------------------
resource "aws_s3_bucket" "omi" {
  count  = local.omi_enabled ? 1 : 0
  bucket = local.omi_kb_bucket
  tags = {
    Name        = local.omi_kb_bucket
    DataClass   = "sensitive-personal"
    Description = "Omi conversations and daily summaries for the knowledge base"
  }
}

resource "aws_s3_bucket_public_access_block" "omi" {
  count                   = local.omi_enabled ? 1 : 0
  bucket                  = aws_s3_bucket.omi[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "omi" {
  count  = local.omi_enabled ? 1 : 0
  bucket = aws_s3_bucket.omi[0].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "omi" {
  count  = local.omi_enabled ? 1 : 0
  bucket = aws_s3_bucket.omi[0].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "omi" {
  count  = local.omi_enabled ? 1 : 0
  bucket = aws_s3_bucket.omi[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.main.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "omi" {
  count  = local.omi_enabled ? 1 : 0
  bucket = aws_s3_bucket.omi[0].id
  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = var.version_retention_days
    }
  }
}

resource "aws_s3_bucket_policy" "omi" {
  count  = local.omi_enabled ? 1 : 0
  bucket = aws_s3_bucket.omi[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.omi[0].arn, "${aws_s3_bucket.omi[0].arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.omi]
}

# ----- KB role: read the Omi KB bucket -------------------------------------
resource "aws_iam_role_policy" "kb_s3_omi" {
  count = local.omi_enabled ? 1 : 0
  name  = "s3-omi-read"
  role  = aws_iam_role.bedrock_kb.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "ListBucket", Effect = "Allow", Action = ["s3:ListBucket"], Resource = [aws_s3_bucket.omi[0].arn] },
      {
        Sid       = "GetObjects"
        Effect    = "Allow"
        Action    = ["s3:GetObject"]
        Resource  = ["${aws_s3_bucket.omi[0].arn}/*"]
        Condition = { StringEquals = { "aws:ResourceAccount" = local.account_id } }
      },
    ]
  })
}

# ----- Data source ---------------------------------------------------------
# Markdown needs no foundation-model parsing: the default parser is cheaper and
# is not subject to the 1,000-files-per-job advanced-parsing limit.
resource "aws_bedrockagent_data_source" "omi" {
  count                = local.omi_enabled ? 1 : 0
  knowledge_base_id    = aws_bedrockagent_knowledge_base.main[0].id
  name                 = "${local.name_prefix}-omi"
  description          = "Omi wearable conversations and daily summaries"
  data_deletion_policy = "RETAIN"

  data_source_configuration {
    type = "S3"
    s3_configuration {
      bucket_arn = aws_s3_bucket.omi[0].arn
    }
  }

  vector_ingestion_configuration {
    chunking_configuration {
      chunking_strategy = "HIERARCHICAL"
      hierarchical_chunking_configuration {
        level_configuration {
          max_tokens = var.hierarchical_parent_max_tokens
        }
        level_configuration {
          max_tokens = var.hierarchical_child_max_tokens
        }
        overlap_tokens = var.hierarchical_overlap_tokens
      }
    }
  }

  depends_on = [aws_iam_role_policy.kb_s3_omi]
}

# ----- Converter Lambda (in the Omi bucket's region) -----------------------
data "archive_file" "omi_convert" {
  count       = local.omi_enabled ? 1 : 0
  type        = "zip"
  source_dir  = "${path.module}/../lambda/omi_convert"
  output_path = "${path.module}/build/omi_convert.zip"
}

resource "aws_iam_role" "omi_convert" {
  count = local.omi_enabled ? 1 : 0
  name  = "${local.name_prefix}-omi-convert-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "omi_convert" {
  count = local.omi_enabled ? 1 : 0
  name  = "omi-convert-permissions"
  role  = aws_iam_role.omi_convert[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.omi_convert[0].arn}:*"
      },
      {
        # Only the text sources: never audio/ or export/profile.json.
        Sid    = "ReadOmiEvents"
        Effect = "Allow"
        Action = ["s3:GetObject"]
        Resource = [for p in concat(local.omi_event_paths, ["export/memories/", "export/action_items/", "export/chat_messages/"]) :
        "${local.omi_source_arn}/${p}*"]
      },
      {
        Sid       = "ListOmiEvents"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [local.omi_source_arn]
        Condition = { StringLike = { "s3:prefix" = ["events/memory/*", "events/day_summary/*", "export/memories/*", "export/action_items/*", "export/chat_messages/*"] } }
      },
      {
        Sid      = "WriteOmiKbBucket"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = ["${aws_s3_bucket.omi[0].arn}/*"]
      },
      {
        Sid      = "ListOmiKbBucket"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.omi[0].arn]
      },
      {
        Sid      = "UseKmsKey"
        Effect   = "Allow"
        Action   = ["kms:GenerateDataKey", "kms:Decrypt"]
        Resource = [aws_kms_key.main.arn]
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "omi_convert" {
  count             = local.omi_enabled ? 1 : 0
  provider          = aws.omi
  name              = "/aws/lambda/${local.name_prefix}-omi-convert"
  retention_in_days = var.lambda_log_retention_days
}

resource "aws_lambda_function" "omi_convert" {
  count            = local.omi_enabled ? 1 : 0
  provider         = aws.omi
  function_name    = "${local.name_prefix}-omi-convert"
  role             = aws_iam_role.omi_convert[0].arn
  runtime          = "python3.12"
  handler          = "handler.handler"
  filename         = data.archive_file.omi_convert[0].output_path
  source_code_hash = data.archive_file.omi_convert[0].output_base64sha256
  timeout          = 900 # the one-off backfill converts every existing object
  memory_size      = 512

  environment {
    variables = {
      SOURCE_BUCKET = var.omi_source_bucket
      SOURCE_REGION = var.omi_source_region
      TARGET_BUCKET = aws_s3_bucket.omi[0].bucket
      TARGET_REGION = var.aws_region
      OWNER         = var.omi_owner
      OWNER_NAME    = var.omi_owner_name
      OWNER_TOPIC   = var.omi_topic
      TIME_ZONE     = var.omi_time_zone
      LOG_LEVEL     = "INFO"
    }
  }

  depends_on = [aws_cloudwatch_log_group.omi_convert, aws_iam_role_policy.omi_convert]
}

resource "aws_lambda_permission" "omi_s3_invoke" {
  count          = local.omi_enabled ? 1 : 0
  provider       = aws.omi
  statement_id   = "AllowOmiBucketInvoke"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.omi_convert[0].function_name
  principal      = "s3.amazonaws.com"
  source_arn     = local.omi_source_arn
  source_account = local.account_id
}

resource "aws_s3_bucket_notification" "omi_source" {
  count    = local.omi_enabled ? 1 : 0
  provider = aws.omi
  bucket   = var.omi_source_bucket

  dynamic "lambda_function" {
    for_each = local.omi_event_paths
    content {
      lambda_function_arn = aws_lambda_function.omi_convert[0].arn
      events              = ["s3:ObjectCreated:*"]
      filter_prefix       = lambda_function.value
      filter_suffix       = ".json"
    }
  }

  depends_on = [aws_lambda_permission.omi_s3_invoke]
}

# ----- Re-index on new Markdown in the Omi KB bucket ------------------------
resource "aws_lambda_permission" "s3_invoke_omi" {
  count          = local.omi_enabled && local.auto_sync_enabled ? 1 : 0
  statement_id   = "AllowOmiKbBucketInvoke"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.auto_sync[0].function_name
  principal      = "s3.amazonaws.com"
  source_arn     = aws_s3_bucket.omi[0].arn
  source_account = local.account_id
}

resource "aws_s3_bucket_notification" "omi_kb" {
  count  = local.omi_enabled && local.auto_sync_enabled ? 1 : 0
  bucket = aws_s3_bucket.omi[0].id

  # Sidecars are written before their document, so triggering on the .md is
  # enough and halves the invocations.
  lambda_function {
    lambda_function_arn = aws_lambda_function.auto_sync[0].arn
    events              = ["s3:ObjectCreated:*", "s3:ObjectRemoved:*"]
    filter_suffix       = ".md"
  }

  depends_on = [aws_lambda_permission.s3_invoke_omi]
}

# Weekly safety net for the Omi data source, an hour after the docs one
# (a knowledge base runs one ingestion job at a time).
resource "aws_scheduler_schedule" "weekly_sync_omi" {
  count = local.omi_enabled && local.auto_sync_enabled ? 1 : 0
  name  = "${local.name_prefix}-weekly-sync-omi"
  flexible_time_window {
    mode = "OFF"
  }
  schedule_expression          = "cron(0 4 ? * SUN *)"
  schedule_expression_timezone = "Europe/Madrid"
  target {
    arn      = aws_lambda_function.auto_sync[0].arn
    role_arn = aws_iam_role.scheduler[0].arn
    input    = jsonencode({ data_source_ids = [aws_bedrockagent_data_source.omi[0].data_source_id] })
  }
}
