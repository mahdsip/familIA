output "query_api_url" {
  description = "RAG retriever endpoint (POST /query, chunks only). Direct RAG access/debug. SigV4/IAM auth."
  value       = "${aws_apigatewayv2_stage.prod.invoke_url}/query"
}

output "ask_api_url" {
  description = "Orchestrator endpoint (POST /ask). The Pi client calls this. Null until enable_orchestrator = true."
  value       = local.orchestrator_enabled ? "${aws_apigatewayv2_stage.prod.invoke_url}/ask" : null
}

output "api_id" {
  description = "API Gateway HTTP API id."
  value       = aws_apigatewayv2_api.main.id
}

output "docs_bucket" {
  description = "S3 bucket where you sync your family documents."
  value       = aws_s3_bucket.docs.bucket
}

output "knowledge_base_id" {
  description = "Bedrock Knowledge Base id (null in phase 1 until enable_knowledge_base = true)."
  value       = var.enable_knowledge_base ? aws_bedrockagent_knowledge_base.main[0].id : null
}

output "data_source_id" {
  description = "Bedrock Knowledge Base data source id (null in phase 1)."
  value       = var.enable_knowledge_base ? aws_bedrockagent_data_source.docs[0].data_source_id : null
}

output "vector_index_arn" {
  description = "S3 Vectors index ARN (immutable attributes)."
  value       = aws_s3vectors_index.main.index_arn
}

output "kms_key_arn" {
  description = "Customer-managed KMS key ARN."
  value       = aws_kms_key.main.arn
}

output "pi_client_user" {
  description = "IAM user for the Raspberry Pi client. Create its access key out-of-band (see README)."
  value       = aws_iam_user.pi_client.name
}

output "aws_region" {
  description = "Region the stack is deployed in (needed for SigV4 signing)."
  value       = var.aws_region
}

output "omi_data_source_id" {
  description = "Omi data source id (null unless omi_source_bucket is set)."
  value       = local.omi_enabled ? aws_bedrockagent_data_source.omi[0].data_source_id : null
}

output "omi_kb_bucket" {
  description = "Bucket holding the converted Omi Markdown documents."
  value       = local.omi_enabled ? aws_s3_bucket.omi[0].bucket : null
}

output "omi_convert_function" {
  description = "Converter Lambda (invoke once with {\"backfill\": true})."
  value       = local.omi_enabled ? aws_lambda_function.omi_convert[0].function_name : null
}

output "whatsapp_sync_user" {
  description = "IAM user for the scheduled WhatsApp sync (create its key with scripts/create_pi_credentials.sh)."
  value       = local.whatsapp_sync_enabled ? aws_iam_user.whatsapp_sync[0].name : null
}

output "omi_read_user" {
  description = "Read-only IAM user for scripts/omi_fetch.py (create its key with scripts/create_pi_credentials.sh)."
  value       = local.omi_read_enabled ? aws_iam_user.omi_read[0].name : null
}
