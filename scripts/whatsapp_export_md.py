#!/usr/bin/env python3
"""Export a decrypted WhatsApp msgstore.db to one Markdown file per chat.

  whatsapp_export_md.py DB OUT_DIR

Each run rewrites every chat file from the full database (backups are full
snapshots) but only touches a file when its content changed, so Nextcloud does
not re-upload unchanged chats. Media is not exported, only a placeholder.
"""
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

TYPES = {1: "imagen", 2: "audio", 3: "vídeo", 4: "contacto", 5: "ubicación", 9: "documento",
         13: "gif", 14: "contacto", 15: "mensaje eliminado", 16: "ubicación en directo",
         20: "sticker", 27: "mensaje de empresa", 42: "foto de una sola visualización",
         55: "mensaje interactivo de empresa", 64: "mensaje eliminado", 90: "llamada",
         99: "mensaje eliminado"}
SYSTEM_TYPES = {7, 10, 11, 12}  # system notices (group events, encryption notices, ...)


def cols(con, table):
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def slug(s, limit=60):
    s = re.sub(r"[^\w\-+. ]", "_", s, flags=re.UNICODE).strip(" ._")
    return (s or "chat")[:limit]


def main(db, out_dir):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    need = {"message": {"chat_row_id", "timestamp", "from_me", "message_type", "text_data"},
            "chat": {"_id", "jid_row_id", "subject"}, "jid": {"_id", "raw_string", "user"}}
    for t, c in need.items():
        missing = c - cols(con, t)
        if missing:
            sys.exit(f"Unsupported schema: table {t} lacks {sorted(missing)} (have {sorted(cols(con, t))})")
    has_sender = "sender_jid_row_id" in cols(con, "message")
    sender_sel = "m.sender_jid_row_id" if has_sender else "NULL"

    jid_user = dict(con.execute("SELECT _id, user FROM jid"))
    chats = con.execute(
        "SELECT c._id, c.subject, j.user, j.raw_string FROM chat c JOIN jid j ON j._id = c.jid_row_id").fetchall()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = unchanged = empty = 0
    for chat_id, subject, user, raw in chats:
        is_group = raw.endswith("@g.us")
        title = subject or (f"+{user}" if user and raw.endswith("@s.whatsapp.net") else user or raw)
        rows = con.execute(
            f"SELECT m.timestamp, m.from_me, m.message_type, m.text_data, {sender_sel} "
            "FROM message m WHERE m.chat_row_id = ? ORDER BY m.timestamp, m._id", (chat_id,)).fetchall()
        lines, current_day, n = [], None, 0
        for ts, from_me, mtype, text, sender_id in rows:
            if mtype in SYSTEM_TYPES and not text:
                continue
            body = (text or "").strip()
            if mtype in TYPES:
                tag = f"[{TYPES[mtype]}]"
                body = f"{tag} {body}".strip()
            elif not body:
                body = f"[tipo {mtype}]"
            when = datetime.fromtimestamp((ts or 0) / 1000)
            day = when.strftime("%Y-%m-%d")
            if day != current_day:
                lines += ["", f"## {day}", ""]
                current_day = day
            who = "Yo" if from_me else (f"+{jid_user.get(sender_id)}" if is_group and jid_user.get(sender_id)
                                        else title)
            body = body.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\n  ")
            lines.append(f"- **{when:%H:%M}** {who}: {body}")
            n += 1
        if n == 0:
            empty += 1
            continue
        head = ["---", f"title: {title!r}", f"jid: {raw!r}", f"group: {str(is_group).lower()}",
                f"messages: {n}", "---", "", f"# {title}"]
        content = "\n".join(head + lines) + "\n"
        path = out / f"{slug(title)}_{slug(user or raw, 40)}.md"
        data = content.encode("utf-8")
        if path.exists() and path.read_bytes() == data:
            unchanged += 1
            continue
        path.write_bytes(data)
        written += 1
    print(f"       markdown: {written} written, {unchanged} unchanged, {empty} empty chats skipped -> {out}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
