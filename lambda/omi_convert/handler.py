"""familIA Omi converter Lambda.

Turns the raw Omi webhook bucket into Markdown documents (plus Bedrock
`.metadata.json` sidecars) in the Omi knowledge-base bucket, so the Knowledge
Base indexes readable conversations instead of escaped JSON envelopes.

Invoked two ways:
  * S3 ObjectCreated on events/memory/ and events/day_summary/ in the Omi bucket
    (one conversation or one daily summary per object).
  * {"backfill": true}: first run. Converts every existing event AND the Omi
    account export (export/memories, export/action_items, export/chat_messages).

Output layout in TARGET_BUCKET:
  conversaciones/YYYY/MM/YYYY-MM-DD_<conversation-id>.md
  resumenes/YYYY/YYYY-MM-DD.md
  export/memorias.md, export/tareas.md, export/chat-omi_YYYY-MM.md
Objects are only rewritten when their content changes (a SHA-256 is kept in the
object metadata), so re-runs do not retrigger ingestion. Conversations Omi marks
as discarded are removed. Audio, profile and internal data are never exported.
Nothing from the payloads is logged.
"""
import hashlib
import json
import logging
import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

EVENT_PREFIXES = ("events/memory/", "events/day_summary/")
_clients = {}


def _env(name, default=""):
    return os.environ.get(name, default)


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(_env("TIME_ZONE", "Europe/Madrid"))
    except Exception:  # missing tzdata: fall back to UTC rather than fail
        return timezone.utc


def _s3(region):
    if region not in _clients:
        import boto3  # provided by the Lambda runtime
        _clients[region] = boto3.client("s3", region_name=region)
    return _clients[region]


def src():
    return _s3(_env("SOURCE_REGION", _env("AWS_REGION")))


def dst():
    return _s3(_env("TARGET_REGION", _env("AWS_REGION")))


# ----- rendering --------------------------------------------------------------

def slug(s, limit=60):
    s = re.sub(r"[^\w\-+. ]", "_", s or "", flags=re.UNICODE).strip(" ._")
    return (s or "x")[:limit]


def parse_dt(value, tz):
    if not isinstance(value, str):
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(tz)


def front(title, **fields):
    lines = ["---", f"title: {title!r}"]
    lines += [f"{k}: {v!r}" if isinstance(v, str) else f"{k}: {v}" for k, v in fields.items() if v not in (None, "")]
    return lines + ["---", "", f"# {title}", ""]


def render_conversation(c, tz):
    """Return (key, markdown, date) for a conversation, or (key, None, None) to delete it."""
    cid = slug(str(c.get("id") or ""), 64)
    start = parse_dt(c.get("started_at") or c.get("created_at"), tz)
    if not cid or start is None:
        return None, None, None
    key = f"conversaciones/{start:%Y/%m}/{start:%Y-%m-%d}_{cid}.md"
    st = c.get("structured") or {}
    segs = [s for s in c.get("transcript_segments") or [] if isinstance(s, dict) and (s.get("text") or "").strip()]
    if c.get("discarded") or not (segs or (st.get("overview") or "").strip()):
        return key, None, None
    title = (st.get("title") or "").strip() or "Conversación"
    lines = front(title, date=f"{start:%Y-%m-%d}", time=f"{start:%H:%M}", language=c.get("language"),
                  category=st.get("category"), place=(c.get("geolocation") or {}).get("address"))
    if (st.get("overview") or "").strip():
        lines += ["## Resumen", "", st["overview"].strip(), ""]
    items = [i["description"].strip() for i in st.get("action_items") or []
             if isinstance(i, dict) and (i.get("description") or "").strip()]
    if items:
        lines += ["## Tareas", ""] + [f"- {i}" for i in items] + [""]
    if segs:
        lines += ["## Transcripción", ""]
        for s in segs:
            t = int(s.get("start") or 0)
            who = "Yo" if s.get("is_user") else f"Persona {s.get('speaker_id', '?')}"
            lines.append(f"- **{who}** ({t // 60:02d}:{t % 60:02d}): {s['text'].strip()}")
    return key, "\n".join(lines) + "\n", start


SUMMARY_SECTIONS = (("highlights", "Destacados", ("topic", "summary")),
                    ("action_items", "Tareas", ("description",)),
                    ("decisions_made", "Decisiones", ("decision",)),
                    ("unresolved_questions", "Preguntas abiertas", ("question",)),
                    ("knowledge_nuggets", "Aprendizajes", ("insight",)),
                    ("locations", "Lugares", ("time", "name")))


def render_day_summary(body, tz):
    s = body.get("summary_json") if isinstance(body, dict) else None
    if not isinstance(s, dict):
        return None, None, None
    sent = parse_dt(body.get("created_at"), tz)
    day = s.get("date") if re.match(r"^\d{4}-\d{2}-\d{2}$", str(s.get("date") or "")) else None
    day = day or (f"{sent:%Y-%m-%d}" if sent else None)
    if not day:
        return None, None, None
    date = datetime.fromisoformat(day).replace(hour=12, tzinfo=tz)
    title = f"Resumen del día {day}"
    stats = s.get("stats") or {}
    lines = front(title, date=day, headline=(s.get("headline") or "").strip(),
                  conversations=stats.get("total_conversations"), minutes=stats.get("total_duration_minutes"))
    if (s.get("overview") or "").strip():
        lines += ["## Resumen", "", s["overview"].strip(), ""]
    for field, heading, keys in SUMMARY_SECTIONS:
        rows = []
        for it in s.get(field) or []:
            if isinstance(it, dict):
                parts = [str(it.get(k)).strip() for k in keys if str(it.get(k) or "").strip()]
                if parts:
                    rows.append("- " + ": ".join(parts))
        if rows:
            lines += [f"## {heading}", ""] + rows + [""]
    return f"resumenes/{day[:4]}/{day}.md", "\n".join(lines) + "\n", date


def render_export(items_by_section, tz):
    """Yield (key, markdown, date) for the one-off Omi account export."""
    def dated(rows):
        out = [(parse_dt(r.get("created_at"), tz), r) for r in rows]
        return sorted(out, key=lambda x: x[0] or datetime.min.replace(tzinfo=timezone.utc))

    mems = [m for m in items_by_section.get("memories", [])
            if (m.get("content") or "").strip() and not m.get("is_dismissed")]
    if mems:
        rows = dated(mems)
        lines = front("Memorias de Omi")
        for d, m in rows:
            lines.append(f"- {d:%Y-%m-%d} [{m.get('category') or 'general'}]: {m['content'].strip()}" if d
                         else f"- [{m.get('category') or 'general'}]: {m['content'].strip()}")
        yield "export/memorias.md", "\n".join(lines) + "\n", rows[-1][0]
    tasks = [a for a in items_by_section.get("action_items", []) if (a.get("description") or "").strip()]
    if tasks:
        rows = dated(tasks)
        lines = front("Tareas de Omi")
        for d, a in rows:
            lines.append(f"- [{'x' if a.get('completed') else ' '}] {a['description'].strip()}"
                         + (f" ({d:%Y-%m-%d})" if d else ""))
        yield "export/tareas.md", "\n".join(lines) + "\n", rows[-1][0]
    months = {}
    for d, m in dated([m for m in items_by_section.get("chat_messages", []) if (m.get("text") or "").strip()]):
        if d:
            months.setdefault(f"{d:%Y-%m}", []).append((d, m))
    for month, msgs in sorted(months.items()):
        lines = front(f"Chat con Omi {month}")
        for d, m in msgs:
            who = "Yo" if m.get("sender") == "human" else "Omi"
            lines.append(f"- **{d:%Y-%m-%d %H:%M}** {who}: " + m["text"].strip().replace("\r\n", "\n").replace("\n", "\n  "))
        yield f"export/chat-omi_{month}.md", "\n".join(lines) + "\n", msgs[-1][0]


def sidecar(key, text, date):
    """Bedrock metadata in the same schema as the family documents."""
    attrs = {
        "topic": _env("OWNER_TOPIC", "conversaciones"),
        "owner": _env("OWNER", "shared"),
        "doc_type": "md",
        "file_name": key.rsplit("/", 1)[-1],
        "source_path": key,
        "subpath": _env("SUBPATH", "omi"),
        "file_size_kb": int(round(len(text.encode("utf-8")) / 1024)),
        "content_type": "document",
        "provider": "omi",
    }
    if _env("OWNER_NAME"):
        attrs["owner_name"] = _env("OWNER_NAME")
    if date:
        attrs["modified_date"] = f"{date:%Y-%m-%d}"
        attrs["year"] = f"{date:%Y}"
    return json.dumps({"metadataAttributes": attrs}, ensure_ascii=False, indent=2) + "\n"


# ----- S3 I/O -----------------------------------------------------------------

def _put_if_changed(key, body, content_type):
    bucket = _env("TARGET_BUCKET")
    digest = hashlib.sha256(body).hexdigest()
    try:
        if dst().head_object(Bucket=bucket, Key=key).get("Metadata", {}).get("sha256") == digest:
            return False
    except Exception as e:  # 404 -> write it
        if getattr(e, "response", {}).get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
            raise
    dst().put_object(Bucket=bucket, Key=key, Body=body, ContentType=content_type, Metadata={"sha256": digest})
    return True


def publish(key, text, date):
    """Write sidecar first, then the document (only .md triggers re-indexing)."""
    if text is None:
        # Only delete what exists: in a versioned bucket a blind delete adds a
        # delete marker and an ObjectRemoved event (a useless re-index).
        bucket = _env("TARGET_BUCKET")
        try:
            dst().head_object(Bucket=bucket, Key=key)
        except Exception as e:
            if getattr(e, "response", {}).get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return "skipped"
            raise
        dst().delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": key}, {"Key": key + ".metadata.json"}],
                                                    "Quiet": True})
        return "deleted"
    _put_if_changed(key + ".metadata.json", sidecar(key, text, date).encode("utf-8"), "application/json")
    return "written" if _put_if_changed(key, text.encode("utf-8"), "text/markdown; charset=utf-8") else "unchanged"


def read_json(key):
    raw = src().get_object(Bucket=_env("SOURCE_BUCKET"), Key=key)["Body"].read()
    return json.loads(raw)


def convert_event(key, tz):
    """Convert one events/... object. Returns a status string."""
    env = read_json(key)
    try:
        payload = json.loads(env.get("payload") or "")
    except (AttributeError, ValueError):
        return "skipped"
    if key.startswith("events/memory/"):
        if not isinstance(payload, dict):
            return "skipped"
        k, text, date = render_conversation(payload, tz)
    else:
        k, text, date = render_day_summary(payload, tz)
    return publish(k, text, date) if k else "skipped"


def list_keys(prefix):
    pages = src().get_paginator("list_objects_v2").paginate(Bucket=_env("SOURCE_BUCKET"), Prefix=prefix)
    for page in pages:
        for o in page.get("Contents", []):
            if o["Key"].endswith(".json"):
                yield o["Key"]


def backfill(tz):
    counts = {}

    def bump(status):
        counts[status] = counts.get(status, 0) + 1

    # Conversations: the same id can arrive as an import and as a webhook.
    # Keep the newest object per id, so the last delivered version wins.
    newest = {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        keys = list(list_keys("events/memory/"))
        envs = pool.map(lambda k: (k, read_json(k)), keys)
        for k, env in envs:
            try:
                c = json.loads(env.get("payload") or "")
            except (AttributeError, ValueError):
                bump("skipped")
                continue
            if isinstance(c, dict) and c.get("id"):
                prev = newest.get(c["id"])
                if prev is None or (env.get("received_at") or "") >= prev[0]:
                    newest[c["id"]] = (env.get("received_at") or "", c)
        docs = [render_conversation(c, tz) for _, c in newest.values()]
        docs += [render_day_summary(json.loads(read_json(k).get("payload") or "{}"), tz)
                 for k in list_keys("events/day_summary/")]
        sections = {}
        for sec in ("memories", "action_items", "chat_messages"):
            sections[sec] = [x for x in pool.map(read_json, list(list_keys(f"export/{sec}/"))) if isinstance(x, dict)]
        docs += list(render_export(sections, tz))
        for status in pool.map(lambda d: publish(*d), [d for d in docs if d[0]]):
            bump(status)
    return counts


def handler(event, context=None):
    tz = _tz()
    if event.get("backfill"):
        counts = backfill(tz)
        logger.info("backfill done: %s", counts)
        return {"backfill": counts}
    counts = {}
    for rec in event.get("Records", []):
        key = urllib.parse.unquote_plus(rec.get("s3", {}).get("object", {}).get("key", ""))
        if not rec.get("eventName", "").startswith("ObjectCreated") or not key.startswith(EVENT_PREFIXES):
            continue
        status = convert_event(key, tz)
        counts[status] = counts.get(status, 0) + 1
    logger.info("events processed: %s", counts)
    return counts
