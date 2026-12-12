"""Synthetic-data tests for the WebDAV fetch listing and the boto3 S3 mirror (no network, no AWS)."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import generate_metadata as gm  # noqa: E402
import whatsapp_fetch as wf  # noqa: E402
import whatsapp_s3_sync as ws  # noqa: E402

LISTING = b"""<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:">
 <d:response><d:href>/remote.php/dav/files/u/backup/whatsapp/backups/</d:href>
  <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
 <d:response><d:href>/remote.php/dav/files/u/backup/whatsapp/backups/msgstore.db.crypt15</d:href>
  <d:propstat><d:prop><d:getetag>"e1"</d:getetag><d:getlastmodified>Sat, 28 Nov 2026 09:04:00 GMT</d:getlastmodified>
  <d:resourcetype/></d:prop></d:propstat></d:response>
 <d:response><d:href>/remote.php/dav/files/u/backup/whatsapp/backups/msgstore-2026-12-04.1.db.crypt15</d:href>
  <d:propstat><d:prop><d:getetag>"e2"</d:getetag><d:resourcetype/></d:prop></d:propstat></d:response>
 <d:response><d:href>/remote.php/dav/files/u/backup/whatsapp/backups/msgstore-increment-1.db.crypt15</d:href>
  <d:propstat><d:prop><d:getetag>"e3"</d:getetag><d:resourcetype/></d:prop></d:propstat></d:response>
</d:multistatus>"""


def test_listing_keeps_only_full_backups():
    got = wf.parse_listing(LISTING)
    assert sorted(got) == ["msgstore-2026-12-04.1.db.crypt15", "msgstore.db.crypt15"]
    href, etag, mtime = got["msgstore.db.crypt15"]
    assert etag == "e1" and href.endswith("/msgstore.db.crypt15") and mtime == datetime(2026, 11, 28, 9, 4, tzinfo=timezone.utc).timestamp()


class FakeS3:
    def __init__(self, keys=()):
        self.objects = {k: b"" for k in keys}
        self.puts, self.deleted = [], []

    def get_paginator(self, _):
        objs = self.objects
        return type("P", (), {"paginate": lambda s, Bucket, Prefix: [
            {"Contents": [{"Key": k} for k in sorted(objs) if k.startswith(Prefix)]}]})()

    def put_object(self, Bucket, Key, Body, ContentType, ServerSideEncryption):
        assert ServerSideEncryption == "aws:kms"
        self.objects[Key] = Body
        self.puts.append(Key)

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)
            self.deleted.append(o["Key"])


def cfg_for(tmp_path):
    p = tmp_path / "familia.config.json"
    p.write_text(json.dumps({"owners": {"alice": "Alice"}, "options": {
        "allowed_extensions": ["md"],
        "root_overrides": {"chats": {"owner": "alice", "topic": "conversaciones", "subpath": "whatsapp"}}}}))
    return gm.load_config(str(p), str(tmp_path))


def test_mirror_uploads_sidecars_first_then_only_changes(tmp_path):
    root = tmp_path / "chats"
    root.mkdir()
    (root / "a.md").write_text("hola")
    (root / "b.md").write_text("adios")
    s3 = FakeS3(keys=["documents/whatsapp/old.md", "documents/whatsapp/old.md.metadata.json"])
    state = {}
    cfg = cfg_for(tmp_path)
    assert ws.sync(s3, root, "bkt", "documents/whatsapp", cfg, state) == (4, 0, 2)
    assert s3.puts[:2] == ["documents/whatsapp/a.md.metadata.json", "documents/whatsapp/b.md.metadata.json"]
    meta = json.loads(s3.objects["documents/whatsapp/a.md.metadata.json"])["metadataAttributes"]
    assert meta["owner"] == "alice" and meta["topic"] == "conversaciones" and meta["subpath"] == "whatsapp"
    assert sorted(s3.deleted) == ["documents/whatsapp/old.md", "documents/whatsapp/old.md.metadata.json"]
    s3.puts.clear()
    (root / "b.md").write_text("adios!")
    up, same, gone = ws.sync(s3, root, "bkt", "documents/whatsapp", cfg, state)
    assert (gone, "documents/whatsapp/b.md" in s3.puts, "documents/whatsapp/a.md" in s3.puts) == (0, True, False)
    assert same >= 2


def test_dry_run_changes_nothing(tmp_path):
    root = tmp_path / "chats"
    root.mkdir()
    (root / "a.md").write_text("hola")
    s3 = FakeS3(keys=["documents/whatsapp/x.md"])
    state = {}
    assert ws.sync(s3, root, "bkt", "documents/whatsapp", cfg_for(tmp_path), state, dry_run=True) == (2, 0, 1)
    assert s3.puts == [] and s3.deleted == [] and "documents/whatsapp/x.md" in s3.objects


import omi_fetch as of  # noqa: E402


class FakeOmiS3:
    def __init__(self, objects):
        self.objects, self.gets = objects, []

    def get_paginator(self, _):
        objs = self.objects
        return type("P", (), {"paginate": lambda s, Bucket, Prefix: [{"Contents": [
            {"Key": k, "ETag": f'"{v[0]}"', "LastModified": datetime(2026, 11, 28, tzinfo=timezone.utc)}
            for k, v in sorted(objs.items()) if k.startswith(Prefix)]}]})()

    def get_object(self, Bucket, Key):
        self.gets.append(Key)
        return {"Body": type("B", (), {"read": lambda s: self.objects[Key][1]})()}


def test_omi_fetch_mirrors_and_prunes(tmp_path):
    s3 = FakeOmiS3({"resumenes/2026/2026-11-28.md": ("e1", b"resumen"),
                    "resumenes/2026/2026-11-28.md.metadata.json": ("e2", b"{}"),
                    "conversaciones/2026/11/2026-11-28_a.md": ("e3", b"conv"),
                    "export/memorias.md": ("e4", b"no")})
    assert of.fetch(s3, "b", tmp_path) == (2, 0, 0)
    assert (tmp_path / "resumenes/2026/2026-11-28.md").read_bytes() == b"resumen"
    assert not (tmp_path / "export").exists() and not list(tmp_path.rglob("*.metadata.json"))
    s3.gets.clear()
    assert of.fetch(s3, "b", tmp_path) == (0, 2, 0) and s3.gets == []
    del s3.objects["conversaciones/2026/11/2026-11-28_a.md"]
    assert of.fetch(s3, "b", tmp_path) == (0, 1, 1)
    assert not (tmp_path / "conversaciones/2026/11/2026-11-28_a.md").exists()
