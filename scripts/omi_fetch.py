#!/usr/bin/env python3
"""Mirror Omi's daily summaries and conversations from S3 to a local folder.

  omi_fetch.py DEST_DIR BUCKET

Downloads the Markdown documents the omi-convert Lambda writes to the Omi
knowledge-base bucket, keeping their layout:
  DEST_DIR/resumenes/YYYY/YYYY-MM-DD.md
  DEST_DIR/conversaciones/YYYY/MM/YYYY-MM-DD_<id>.md
Metadata sidecars are not downloaded. Only objects whose ETag changed are
fetched (state in DEST_DIR/.fetch-state.json); local files that are gone from
S3 (e.g. conversations Omi discarded) are removed. Needs s3:ListBucket and
s3:GetObject on those prefixes (IAM user familia-omi-read) and AWS_REGION.
"""
import json
import os
import sys
from pathlib import Path

PREFIXES = ("resumenes/", "conversaciones/")


def list_remote(s3, bucket):
    out = {}
    for prefix in PREFIXES:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            for o in page.get("Contents", []):
                if o["Key"].endswith(".md"):
                    out[o["Key"]] = (o["ETag"].strip('"'), o["LastModified"].timestamp())
    return out


def safe_target(dest, key):
    target = (dest / key).resolve()
    if dest.resolve() not in target.parents:
        raise ValueError(f"refusing key outside the folder: {key}")
    return target


def fetch(s3, bucket, dest):
    dest.mkdir(parents=True, exist_ok=True)
    state_file = dest / ".fetch-state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    remote = list_remote(s3, bucket)
    got = kept = 0
    for key, (etag, mtime) in sorted(remote.items()):
        target = safe_target(dest, key)
        if state.get(key) == etag and target.exists():
            kept += 1
            continue
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".part")
        tmp.write_bytes(body)
        os.utime(tmp, (mtime, mtime))
        os.replace(tmp, target)
        state[key] = etag
        got += 1
    removed = 0
    for prefix in PREFIXES:
        for local in (dest / prefix).rglob("*.md") if (dest / prefix).is_dir() else []:
            key = local.relative_to(dest).as_posix()
            if key not in remote:
                local.unlink()
                state.pop(key, None)
                removed += 1
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    os.replace(tmp, state_file)
    return got, kept, removed


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    import boto3
    dest, bucket = Path(argv[0]), argv[1]
    s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION"))
    got, kept, removed = fetch(s3, bucket, dest)
    print(f"       omi: {got} downloaded, {kept} unchanged, {removed} removed -> {dest}")


if __name__ == "__main__":
    main(sys.argv[1:])
