"""familIA auto-sync Lambda.

Triggers a Bedrock Knowledge Base ingestion job so newly uploaded / changed
documents get (re)indexed. Invoked three ways:
  * S3 event notification when an object is created/removed in a data-source
    bucket: only that bucket's data source is synced.
  * EventBridge schedule with {"data_source_ids": [...]}: those data sources.
  * Any other event (e.g. the weekly schedule without input): every data source.

DATA_SOURCES maps bucket name -> data source id (JSON). DATA_SOURCE_ID is the
legacy single-source setting and is still honoured.
To avoid launching many overlapping jobs during a bulk sync, it first checks
whether an ingestion job is already IN_PROGRESS or STARTING and, if so, skips.
"""
import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

KNOWLEDGE_BASE_ID = os.environ["KNOWLEDGE_BASE_ID"]
DATA_SOURCES = json.loads(os.environ.get("DATA_SOURCES") or "{}")
if not DATA_SOURCES and os.environ.get("DATA_SOURCE_ID"):
    DATA_SOURCES = {"": os.environ["DATA_SOURCE_ID"]}
REGION = os.environ.get("AWS_REGION", "eu-central-1")

_bedrock = boto3.client("bedrock-agent", region_name=REGION)

ACTIVE_STATES = {"STARTING", "IN_PROGRESS"}


def _has_active_job(data_source_id):
    try:
        resp = _bedrock.list_ingestion_jobs(
            knowledgeBaseId=KNOWLEDGE_BASE_ID,
            dataSourceId=data_source_id,
            maxResults=5,
            sortBy={"attribute": "STARTED_AT", "order": "DESCENDING"},
        )
    except Exception:
        logger.exception("list_ingestion_jobs failed; proceeding to start a job")
        return False
    for job in resp.get("ingestionJobSummaries", []):
        if job.get("status") in ACTIVE_STATES:
            logger.info("Ingestion job %s already %s; skipping", job.get("ingestionJobId"), job.get("status"))
            return True
    return False


def _targets(event):
    buckets = {r.get("s3", {}).get("bucket", {}).get("name") for r in event.get("Records", [])}
    buckets.discard(None)
    if buckets:
        ids = [DATA_SOURCES[b] for b in buckets if b in DATA_SOURCES]
        if not ids and "" in DATA_SOURCES:  # legacy single source
            ids = [DATA_SOURCES[""]]
        return ids
    wanted = event.get("data_source_ids")
    if wanted:
        return [d for d in wanted if d in DATA_SOURCES.values()]
    return list(dict.fromkeys(DATA_SOURCES.values()))


def _start(data_source_id):
    if _has_active_job(data_source_id):
        return {"dataSourceId": data_source_id, "started": False, "reason": "ingestion already running"}
    try:
        resp = _bedrock.start_ingestion_job(
            knowledgeBaseId=KNOWLEDGE_BASE_ID,
            dataSourceId=data_source_id,
            description="Auto-sync triggered ingestion",
        )
    except _bedrock.exceptions.ConflictException:
        # Another data source of the same knowledge base is ingesting.
        logger.info("Knowledge base busy; skipping data source %s", data_source_id)
        return {"dataSourceId": data_source_id, "started": False, "reason": "knowledge base busy"}
    except Exception as e:
        # A bulk upload fires one event per object; StartIngestionJob is rate
        # limited, and a job is already being started for the burst anyway.
        if getattr(e, "response", {}).get("Error", {}).get("Code") != "ThrottlingException":
            raise
        logger.info("StartIngestionJob throttled; skipping data source %s", data_source_id)
        return {"dataSourceId": data_source_id, "started": False, "reason": "throttled"}
    job_id = resp.get("ingestionJob", {}).get("ingestionJobId")
    logger.info("Started ingestion job %s for data source %s", job_id, data_source_id)
    return {"dataSourceId": data_source_id, "started": True, "ingestionJobId": job_id}


def handler(event, context):
    results = [_start(d) for d in _targets(event or {})]
    if len(results) == 1:  # keep the original single-source response shape
        return results[0]
    return {"results": results}
