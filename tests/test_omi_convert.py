"""Synthetic-data tests for lambda/omi_convert and lambda/auto_sync (no AWS, no real Omi data)."""
import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True  # keep __pycache__ out of the Lambda zips


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class NotFound(Exception):
    response = {"Error": {"Code": "404"}}


class FakeS3:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.puts = []

    def get_object(self, Bucket, Key):
        data = self.objects[Key]
        return {"Body": types.SimpleNamespace(read=lambda: data)}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise NotFound()
        return {"Metadata": self.meta.get(Key, {})}

    def put_object(self, Bucket, Key, Body, ContentType, Metadata):
        self.objects[Key] = Body
        self.meta = getattr(self, "meta", {})
        self.meta[Key] = Metadata
        self.puts.append(Key)

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)

    def get_paginator(self, _):
        objs = self.objects
        return types.SimpleNamespace(paginate=lambda Bucket, Prefix: [
            {"Contents": [{"Key": k} for k in sorted(objs) if k.startswith(Prefix)]}])


def conv(cid, discarded=False, received="2026-01-02T10:00:00+00:00", title="Cena"):
    c = {"id": cid, "discarded": discarded, "started_at": "2026-01-02T10:00:00+00:00", "language": "es",
         "structured": {"title": title, "overview": "Resumen", "action_items": [{"description": "Comprar pan"}]},
         "transcript_segments": [{"text": "hola", "is_user": True, "speaker_id": 0, "start": 65},
                                 {"text": "vale", "is_user": False, "speaker_id": 1, "start": 70}]}
    return json.dumps({"received_at": received, "kind": "memory", "payload": json.dumps(c)}).encode()


def summary():
    body = {"created_at": "2026-01-02T21:00:00+00:00",
            "summary_json": {"date": "2026-01-02", "headline": "Día tranquilo", "overview": "Poco que contar",
                             "stats": {"total_conversations": 2},
                             "highlights": [{"topic": "Cena", "summary": "Cena en casa"}],
                             "decisions_made": [{"decision": "Ir al cine"}]}}
    return json.dumps({"kind": "day_summary", "payload": json.dumps(body)}).encode()


def setup(monkeypatch, source):
    monkeypatch.setenv("SOURCE_BUCKET", "src")
    monkeypatch.setenv("TARGET_BUCKET", "dst")
    monkeypatch.setenv("OWNER", "alice")
    monkeypatch.setenv("OWNER_NAME", "Alice Example")
    monkeypatch.setenv("OWNER_TOPIC", "conversaciones")
    h = load("omi_convert", ROOT / "lambda/omi_convert/handler.py")
    s, d = FakeS3(source), FakeS3()
    monkeypatch.setattr(h, "src", lambda: s)
    monkeypatch.setattr(h, "dst", lambda: d)
    return h, s, d


def test_event_conversation_and_sidecar(monkeypatch):
    h, _, d = setup(monkeypatch, {"events/memory/2026/01/02/a.json": conv("c1")})
    rec = {"eventName": "ObjectCreated:Put", "s3": {"object": {"key": "events/memory/2026/01/02/a.json"}}}
    assert h.handler({"Records": [rec]}) == {"written": 1}
    key = "conversaciones/2026/01/2026-01-02_c1.md"
    text = d.objects[key].decode()
    assert "# Cena" in text and "**Yo** (01:05): hola" in text and "**Persona 1**" in text and "- Comprar pan" in text
    meta = json.loads(d.objects[key + ".metadata.json"])["metadataAttributes"]
    assert meta["owner"] == "alice" and meta["topic"] == "conversaciones" and meta["subpath"] == "omi"
    assert meta["year"] == "2026" and meta["provider"] == "omi" and meta["owner_name"] == "Alice Example"
    assert d.puts == [key + ".metadata.json", key]  # sidecar first
    # Same event again: nothing rewritten (no re-index).
    assert h.handler({"Records": [rec]}) == {"unchanged": 1}


def test_discarded_conversation_is_removed(monkeypatch):
    h, s, d = setup(monkeypatch, {"events/memory/x/a.json": conv("c1")})
    rec = {"eventName": "ObjectCreated:Put", "s3": {"object": {"key": "events/memory/x/a.json"}}}
    h.handler({"Records": [rec]})
    s.objects["events/memory/x/a.json"] = conv("c1", discarded=True)
    assert h.handler({"Records": [rec]}) == {"deleted": 1}
    assert not [k for k in d.objects if k.startswith("conversaciones/")]


def test_day_summary_and_ignored_keys(monkeypatch):
    h, _, d = setup(monkeypatch, {"events/day_summary/2026/01/02/s.json": summary()})
    recs = [{"eventName": "ObjectCreated:Put", "s3": {"object": {"key": "events/day_summary/2026/01/02/s.json"}}},
            {"eventName": "ObjectCreated:Put", "s3": {"object": {"key": "audio/u/1.pcm"}}}]
    assert h.handler({"Records": recs}) == {"written": 1}
    text = d.objects["resumenes/2026/2026-01-02.md"].decode()
    assert "Día tranquilo" in text and "- Cena: Cena en casa" in text and "## Decisiones" in text


def test_backfill_includes_export_and_dedupes(monkeypatch):
    h, _, d = setup(monkeypatch, {
        "events/memory/2026/01/02/import-c1.json": conv("c1", received="2026-01-01T00:00:00+00:00", title="Viejo"),
        "events/memory/2026/01/02/hook.json": conv("c1", received="2026-01-03T00:00:00+00:00", title="Nuevo"),
        "events/day_summary/2026/01/02/s.json": summary(),
        "export/memories/m1.json": json.dumps({"content": "Le gusta el té", "category": "interesting",
                                               "created_at": "2026-01-03T09:00:00+00:00"}).encode(),
        "export/memories/m2.json": json.dumps({"content": "borrada", "is_dismissed": True}).encode(),
        "export/action_items/t1.json": json.dumps({"description": "Llamar", "completed": True,
                                                   "created_at": "2026-01-04T09:00:00+00:00"}).encode(),
        "export/chat_messages/c1.json": json.dumps({"text": "pregunta", "sender": "human",
                                                    "created_at": "2026-01-05T09:00:00+00:00"}).encode(),
        "export/profile.json": b'{"stripe_customer_id": "SECRET"}',
    })
    assert h.handler({"backfill": True}) == {"backfill": {"written": 5}}
    docs = sorted(k for k in d.objects if k.endswith(".md"))
    assert docs == ["conversaciones/2026/01/2026-01-02_c1.md", "export/chat-omi_2026-01.md",
                    "export/memorias.md", "export/tareas.md", "resumenes/2026/2026-01-02.md"]
    assert "# Nuevo" in d.objects[docs[0]].decode()
    assert "borrada" not in d.objects["export/memorias.md"].decode()
    assert "[x] Llamar" in d.objects["export/tareas.md"].decode()
    assert b"SECRET" not in b"".join(d.objects.values())
    assert h.handler({"backfill": True}) == {"backfill": {"unchanged": 5}}


# ----- auto-sync routing --------------------------------------------------------

class FakeBedrock:
    class exceptions:
        class ConflictException(Exception):
            pass

    def __init__(self, busy=()):
        self.started, self.busy = [], set(busy)

    def list_ingestion_jobs(self, **kw):
        return {"ingestionJobSummaries": []}

    def start_ingestion_job(self, knowledgeBaseId, dataSourceId, description):
        if dataSourceId == "THROTTLED":
            e = Exception()
            e.response = {"Error": {"Code": "ThrottlingException"}}
            raise e
        if dataSourceId in self.busy:
            raise self.exceptions.ConflictException()
        self.started.append(dataSourceId)
        return {"ingestionJob": {"ingestionJobId": "job-" + dataSourceId}}


def load_auto_sync(monkeypatch, env, bedrock):
    monkeypatch.setenv("KNOWLEDGE_BASE_ID", "KB")
    for k in ("DATA_SOURCES", "DATA_SOURCE_ID"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    fake_boto3 = types.SimpleNamespace(client=lambda *a, **k: bedrock)
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    return load("auto_sync", ROOT / "lambda/auto_sync/handler.py")


def s3_event(bucket):
    return {"Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": "a.md"}}}]}


def test_auto_sync_routes_by_bucket(monkeypatch):
    b = FakeBedrock()
    h = load_auto_sync(monkeypatch, {"DATA_SOURCES": json.dumps({"docs": "DS1", "omi": "DS2"})}, b)
    assert h.handler(s3_event("omi"), None)["dataSourceId"] == "DS2"
    assert h.handler({"data_source_ids": ["DS1"]}, None)["started"] is True
    assert b.started == ["DS2", "DS1"]
    assert len(h.handler({}, None)["results"]) == 2


def test_auto_sync_legacy_and_busy(monkeypatch):
    b = FakeBedrock(busy={"DS1"})
    h = load_auto_sync(monkeypatch, {"DATA_SOURCE_ID": "DS1"}, b)
    assert h.handler(s3_event("anything"), None) == {"dataSourceId": "DS1", "started": False,
                                                     "reason": "knowledge base busy"}


def test_auto_sync_throttled_is_skipped(monkeypatch):
    h = load_auto_sync(monkeypatch, {"DATA_SOURCE_ID": "THROTTLED"}, FakeBedrock())
    assert h.handler(s3_event("x"), None)["reason"] == "throttled"
