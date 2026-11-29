# ---------------------------------------------------------------------------
# IAM user for the unattended WhatsApp sync (scripts/whatsapp_sync.sh)
#
# A scheduled job cannot renew an SSO session, so it gets its own user with
# the least privilege `sync_docs.sh` needs for ONE prefix of the docs bucket:
# list it, upload and delete objects there. It cannot read documents, touch
# other prefixes or call Bedrock. As with the Pi client, the access key is
# created out-of-band (scripts/create_pi_credentials.sh), never in state.
# ---------------------------------------------------------------------------
locals {
  whatsapp_sync_enabled = var.whatsapp_sync_prefix != ""
  whatsapp_sync_prefix  = trimsuffix(var.whatsapp_sync_prefix, "/")
}

resource "aws_iam_user" "whatsapp_sync" {
  count = local.whatsapp_sync_enabled ? 1 : 0
  name  = "${local.name_prefix}-whatsapp-sync"
  path  = "/familia/"
}

resource "aws_iam_user_policy" "whatsapp_sync" {
  count = local.whatsapp_sync_enabled ? 1 : 0
  name  = "sync-whatsapp-prefix"
  user  = aws_iam_user.whatsapp_sync[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListPrefix"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [aws_s3_bucket.docs.arn]
        Condition = { StringLike = { "s3:prefix" = ["${local.whatsapp_sync_prefix}/*", local.whatsapp_sync_prefix] } }
      },
      {
        Sid      = "WritePrefix"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = ["${aws_s3_bucket.docs.arn}/${local.whatsapp_sync_prefix}/*"]
      },
      {
        # Uploads with --sse aws:kms; covers the project key if it is ever
        # passed explicitly (the AWS managed aws/s3 key needs no IAM grant).
        Sid       = "EncryptUploads"
        Effect    = "Allow"
        Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
        Resource  = [aws_kms_key.main.arn]
        Condition = { StringEquals = { "kms:ViaService" = "s3.${var.aws_region}.amazonaws.com" } }
      },
    ]
  })
}
