# ---------------------------------------------------------------------------
# IAM user that lets a home host keep a local copy of the Omi documents
# (scripts/omi_fetch.py): the daily summaries and conversations the
# omi-convert Lambda writes. Read-only, two prefixes, plus invoking the
# orchestrator's model so the same host can extract the meals mentioned in
# the conversations (scripts/omi_food.py). Nothing else. As with the
# other client users, the access key is created out-of-band
# (scripts/create_pi_credentials.sh), never in Terraform state.
# ---------------------------------------------------------------------------
locals {
  omi_read_enabled  = local.omi_enabled && var.enable_omi_read_user
  omi_read_prefixes = ["resumenes/", "conversaciones/"]
}

resource "aws_iam_user" "omi_read" {
  count = local.omi_read_enabled ? 1 : 0
  name  = "${local.name_prefix}-omi-read"
  path  = "/familia/"
}

resource "aws_iam_user_policy" "omi_read" {
  count = local.omi_read_enabled ? 1 : 0
  name  = "read-omi-documents"
  user  = aws_iam_user.omi_read[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListPrefixes"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [aws_s3_bucket.omi[0].arn]
        Condition = { StringLike = { "s3:prefix" = [for p in local.omi_read_prefixes : "${p}*"] } }
      },
      {
        Sid      = "ReadDocuments"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = [for p in local.omi_read_prefixes : "${aws_s3_bucket.omi[0].arn}/${p}*"]
      },
      {
        # scripts/omi_food.py: one small Converse call per conversation. Same
        # model and inference-profile rules as the orchestrator.
        Sid    = "InvokeFoodExtractionModel"
        Effect = "Allow"
        Action = ["bedrock:InvokeModel"]
        Resource = distinct(concat(
          [local.orchestrator_model_arn],
          var.use_inference_profiles ? [local.orchestrator_fm_wildcard_arn] : [],
        ))
      },
      {
        Sid       = "DecryptViaS3"
        Effect    = "Allow"
        Action    = ["kms:Decrypt"]
        Resource  = [aws_kms_key.main.arn]
        Condition = { StringEquals = { "kms:ViaService" = "s3.${var.aws_region}.amazonaws.com" } }
      },
    ]
  })
}
