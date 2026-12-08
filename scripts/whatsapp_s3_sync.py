#!/usr/bin/env python3
"""Mirror a folder of WhatsApp Markdown chats to S3, with metadata sidecars, using boto3.

  whatsapp_s3_sync.py ROOT BUCKET KEY_PREFIX [--config FILE] [--state FILE] [--dry-run]

A small replacement for `sync_docs.sh` on machines without AWS CLI v2 (for
example 32-bit Raspberry Pi OS). For every ROOT/*.md it uploads the document
and its `<file>.metadata.json` sidecar (built by generate_metadata.py, so the
metadata is identical to sync_docs.sh, including options.root_overrides) to
s3://BUCKET/KEY_PREFIX/, encrypted with aws:kms. Sidecars go first, so a
document is never indexed without its metadata. Objects under KEY_PREFIX that
no local file produces are deleted.

Needs only s3:ListBucket, s3:PutObject and s3:DeleteObject on the prefix: the
state file (sha256 per uploaded key) decides what changed, never S3 reads. If
the state file is missing, everything is uploaded once.
"""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_metadata as gm  # noqa: E402


def build(root, cfg, prefix):
    """Return {key: (bytes, content_type)} for the documents and their sidecars."""
    out = {}
    for path in sorted(root.glob("*.md")):
        key = f"{prefix}/{path.name}"
        payload = gm.build_payload(str(root), str(path), cfg)
        out[key] = (path.read_bytes(), "text/markdown; charset=utf-8")
        out[key + ".metadata.json"] = (
            (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), "application/json")
    return out


def list_keys(s3, bucket, prefix):
    keys = set()
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/"):
        keys.update(o["Key"] for o in page.get("Contents", []))
    return keys


def sync(s3, root, bucket, prefix, cfg, state, dry_run=False):
    want = build(root, cfg, prefix)
    remote = list_keys(s3, bucket, prefix)
    uploaded = unchanged = 0
    # Sidecars first, then documents.
    for key in sorted(want, key=lambda k: (not k.endswith(".metadata.json"), k)):
        body, ctype = want[key]
        digest = hashlib.sha256(body).hexdigest()
        if state.get(key) == digest and key in remote:
            unchanged += 1
            continue
        if not dry_run:
            s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType=ctype, ServerSideEncryption="aws:kms")
            state[key] = digest
        uploaded += 1
    stale = sorted(remote - set(want))
    for i in range(0, len(stale), 1000):
        if not dry_run:
            s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in stale[i:i + 1000]],
                                                     "Quiet": True})
    for k in stale:
        state.pop(k, None)
    return uploaded, unchanged, len(stale)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root")
    ap.add_argument("bucket")
    ap.add_argument("prefix")
    ap.add_argument("--config", default=os.environ.get("FAMILIA_CONFIG"))
    ap.add_argument("--state")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root)
    if not root.is_dir():
        sys.exit(f"Not a directory: {root}")
    cfg = gm.load_config(a.config, str(HERE))
    state_path = Path(a.state) if a.state else root.parent / ".s3-state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    import boto3  # imported late so tests can run without it
    s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION"))
    up, same, deleted = sync(s3, root, a.bucket, a.prefix.strip("/"), cfg, state, a.dry_run)
    if not a.dry_run:
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True))
        os.replace(tmp, state_path)
    verb = "would upload" if a.dry_run else "uploaded"
    print(f"       s3: {verb} {up}, unchanged {same}, deleted {deleted} -> s3://{a.bucket}/{a.prefix.strip('/')}/")


if __name__ == "__main__":
    main()
