#!/usr/bin/env python3
"""Export a decrypted WhatsApp msgstore.db to one Markdown file per chat.

  whatsapp_export_md.py DB OUT_DIR [CONTACTS_JSON] [--days DAYS_DIR]

Each run rewrites every chat file from the full database (backups are full
snapshots) but only touches a file when its content changed, so Nextcloud does
not re-upload unchanged chats. Media is not exported, only a placeholder.

CONTACTS_JSON (optional, from whatsapp_contacts.py) maps phone numbers in
international format without "+" to names. With it, one-to-one chats and group
senders show the contact's name instead of the number. Chats WhatsApp keeps
under a privacy id (@lid) are resolved to the phone number through the
jid_map table and merged with the phone-number chat of the same person.
Markdown files in OUT_DIR that no chat produces any more (renamed or merged
chats) are deleted, so OUT_DIR must only hold this exporter's output.

--days DAYS_DIR also writes DAYS_DIR/YYYY/YYYY-MM-DD.json: for every day with
messages, each chat's name, group flag, message count, first and last time and
the day's lines ("HH:MM who: text"). familia-mcp's conv_* tools read it.
"""
import json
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
PHONE_SERVER = "@s.whatsapp.net"


def cols(con, table):
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def slug(s, limit=60):
    s = re.sub(r"[^\w\-+. ]", "_", s, flags=re.UNICODE).strip(" ._")
    return (s or "chat")[:limit]


def load_contacts(path):
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items() if str(v).strip()}


def main(db, out_dir, contacts_path=None, days_dir=None):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    need = {"message": {"chat_row_id", "timestamp", "from_me", "message_type", "text_data"},
            "chat": {"_id", "jid_row_id", "subject"}, "jid": {"_id", "raw_string", "user"}}
    for t, c in need.items():
        missing = c - cols(con, t)
        if missing:
            sys.exit(f"Unsupported schema: table {t} lacks {sorted(missing)} (have {sorted(cols(con, t))})")
    has_sender = "sender_jid_row_id" in cols(con, "message")
    sender_sel = "m.sender_jid_row_id" if has_sender else "NULL"
    contacts = load_contacts(contacts_path)

    jids = {i: (user, raw) for i, user, raw in con.execute("SELECT _id, user, raw_string FROM jid")}
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    lid_to_jid = dict(con.execute("SELECT lid_row_id, jid_row_id FROM jid_map")) if "jid_map" in tables else {}

    def phone_of(jid_id):
        """Phone number (digits) of a jid row, resolving @lid privacy ids."""
        user, raw = jids.get(jid_id, (None, ""))
        if raw.endswith("@lid") and jid_id in lid_to_jid:
            user, raw = jids.get(lid_to_jid[jid_id], (None, ""))
        return user if user and raw.endswith(PHONE_SERVER) else None

    def person(jid_id):
        phone = phone_of(jid_id)
        if phone:
            return contacts.get(phone) or f"+{phone}"
        user, raw = jids.get(jid_id, (None, ""))
        return user or raw or None

    # Group the chats by person: a @lid chat and the phone-number chat of the
    # same contact become one file.
    groups = {}
    for chat_id, subject, jid_id in con.execute("SELECT _id, subject, jid_row_id FROM chat"):
        user, raw = jids.get(jid_id, (None, ""))
        is_group = raw.endswith("@g.us")
        phone = None if is_group else phone_of(jid_id)
        key = f"tel:{phone}" if phone else raw
        g = groups.setdefault(key, {"ids": [], "subject": subject, "jid_id": jid_id, "raw": raw,
                                    "is_group": is_group, "phone": phone, "user": user})
        g["ids"].append(chat_id)
        if raw.endswith(PHONE_SERVER):  # prefer the phone-number jid for the header
            g.update(jid_id=jid_id, raw=raw, user=user)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    days = {}  # "YYYY-MM-DD" -> list of chat entries
    produced = set()
    written = unchanged = empty = 0
    for g in groups.values():
        is_group, phone = g["is_group"], g["phone"]
        if g["subject"]:
            title = g["subject"]
        elif phone:
            title = contacts.get(phone) or f"+{phone}"
        else:
            title = g["user"] or g["raw"]
        marks = ",".join("?" * len(g["ids"]))
        rows = con.execute(
            f"SELECT m.timestamp, m.from_me, m.message_type, m.text_data, {sender_sel} "
            f"FROM message m WHERE m.chat_row_id IN ({marks}) ORDER BY m.timestamp, m._id", g["ids"]).fetchall()
        lines, current_day, n = [], None, 0
        day_lines = {}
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
            if from_me:
                who = "Yo"
            elif is_group:
                who = person(sender_id) or title
            else:
                who = title
            body = body.replace("\r\n", "\n").replace("\r", "\n")
            day_lines.setdefault(day, []).append(f"{when:%H:%M} {who}: {body}")
            body = body.replace("\n", "\n  ")
            lines.append(f"- **{when:%H:%M}** {who}: {body}")
            n += 1
        if n == 0:
            empty += 1
            continue
        for day, dl in day_lines.items():
            days.setdefault(day, []).append({"chat": title, "group": is_group, "messages": len(dl),
                                             "first": dl[0][:5], "last": dl[-1][:5], "lines": dl})
        head = ["---", f"title: {title!r}", f"jid: {g['raw']!r}", f"group: {str(is_group).lower()}",
                f"messages: {n}", "---", "", f"# {title}"]
        content = "\n".join(head + lines) + "\n"
        path = out / f"{slug(title)}_{slug(phone or g['user'] or g['raw'], 40)}.md"
        produced.add(path.name)
        data = content.encode("utf-8")
        if path.exists() and path.read_bytes() == data:
            unchanged += 1
            continue
        path.write_bytes(data)
        written += 1
    removed = 0
    for old in out.glob("*.md"):
        if old.name not in produced:
            old.unlink()
            removed += 1
    day_note = ""
    if days_dir:
        day_note = ", " + write_days(Path(days_dir), days)
    named = sum(1 for g in groups.values() if g["phone"] and g["phone"] in contacts)
    print(f"       markdown: {written} written, {unchanged} unchanged, {removed} removed, "
          f"{empty} empty chats skipped, {named} chats named from contacts{day_note} -> {out}")


def write_days(root, days):
    """One JSON per day; only changed files are rewritten, stale ones removed."""
    root.mkdir(parents=True, exist_ok=True)
    wanted, written = set(), 0
    for day, chats in days.items():
        path = root / day[:4] / f"{day}.json"
        wanted.add(path)
        chats = sorted(chats, key=lambda c: (c["first"], c["chat"]))
        data = (json.dumps({"date": day, "chats": chats}, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
        if path.exists() and path.read_bytes() == data:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        written += 1
    removed = 0
    for old in root.glob("*/*.json"):
        if old not in wanted:
            old.unlink()
            removed += 1
    return f"days: {len(days)} ({written} written, {removed} removed)"


if __name__ == "__main__":
    args = sys.argv[1:]
    days_arg = None
    if "--days" in args:
        i = args.index("--days")
        if i + 1 >= len(args):
            sys.exit(__doc__)
        days_arg = args[i + 1]
        del args[i:i + 2]
    if len(args) not in (2, 3):
        sys.exit(__doc__)
    main(*args, days_dir=days_arg)
