"""Tests for scripts/whatsapp_export_md.py (synthetic database, no personal data).

Run from the repo root:  python -m pytest tests/test_whatsapp_export.py
"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import whatsapp_export_md as exp  # noqa: E402

T0 = 1_700_000_000_000  # 2023-11-14 UTC, in ms


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "msgstore.db"
    c = sqlite3.connect(path)
    c.executescript("""
    create table jid(_id integer primary key, raw_string text, user text);
    create table chat(_id integer primary key, jid_row_id int, subject text);
    create table message(_id integer primary key, chat_row_id int, from_me int,
        sender_jid_row_id int, timestamp int, message_type int, text_data text);
    insert into jid values (1,'111@s.whatsapp.net','111'),(2,'1-2@g.us','1-2'),
        (3,'222@s.whatsapp.net','222'),(4,'333@s.whatsapp.net','333');
    insert into chat values (1,1,null),(2,2,'Grupo/Prueba: 1'),(3,3,null);
    """)
    rows = [(1, 0, 0, T0, 0, "Hola"), (1, 1, 0, T0 + 60_000, 0, "Qué tal\nmultilínea"),
            (1, 0, 0, T0 + 86_400_000, 1, "foto"), (2, 0, 4, T0, 0, "msg grupo"),
            (2, 1, 0, T0 + 1, 2, None), (1, 0, 0, T0 + 120_000, 0, "a\r\nb\rc"), (3, 0, 0, T0, 7, None)]  # chat 3: system notice only
    c.executemany("insert into message(chat_row_id,from_me,sender_jid_row_id,timestamp,"
                  "message_type,text_data) values (?,?,?,?,?,?)", rows)
    c.commit()
    return path


def test_one_file_per_chat_with_content(db, tmp_path):
    out = tmp_path / "chats"
    exp.main(str(db), str(out))
    files = sorted(p.name for p in out.iterdir())
    assert len(files) == 2                      # system-only chat skipped
    one = next(out.glob("*111.md")).read_text(encoding="utf-8")
    assert "messages: 4" in one and "Yo: Qué tal\n  multilínea" in one
    assert "[imagen] foto" in one and one.count("\n## ") == 2   # two days
    group = next(out.glob("Grupo_Prueba*.md")).read_text(encoding="utf-8")
    assert "+333: msg grupo" in group and "[audio]" in group


def test_unchanged_files_are_not_rewritten(db, tmp_path):
    out = tmp_path / "chats"
    exp.main(str(db), str(out))
    f = next(out.glob("*111.md"))
    before = f.stat().st_mtime_ns
    exp.main(str(db), str(out))
    assert f.stat().st_mtime_ns == before


def test_unsupported_schema_exits_with_message(tmp_path):
    p = tmp_path / "bad.db"
    sqlite3.connect(p).executescript("create table message(_id int); create table chat(_id int);"
                                     "create table jid(_id int);")
    with pytest.raises(SystemExit) as e:
        exp.main(str(p), str(tmp_path / "o"))
    assert "Unsupported schema" in str(e.value)


def test_carriage_returns_normalised_and_stable(db, tmp_path):
    out = tmp_path / "chats"
    exp.main(str(db), str(out))
    f = next(out.glob("*111.md"))
    assert b"\r" not in f.read_bytes()
    assert "a\n  b\n  c" in f.read_text(encoding="utf-8")
    before = f.stat().st_mtime_ns
    exp.main(str(db), str(out))
    assert f.stat().st_mtime_ns == before


def test_business_view_once_and_revoked_types_are_labelled(db, tmp_path):
    c = sqlite3.connect(db)
    c.executemany("insert into message(chat_row_id,from_me,sender_jid_row_id,timestamp,"
                  "message_type,text_data) values (?,?,?,?,?,?)",
                  [(1, 0, 0, T0 + 200_000 + i, t, None) for i, t in enumerate((27, 42, 55, 64))])
    c.commit()
    out = tmp_path / "chats"
    exp.main(str(db), str(out))
    text = next(out.glob("*111.md")).read_text(encoding="utf-8")
    for label in ("[mensaje de empresa]", "[foto de una sola visualización]",
                  "[mensaje interactivo de empresa]", "[mensaje eliminado]"):
        assert label in text
    assert "[tipo" not in text
