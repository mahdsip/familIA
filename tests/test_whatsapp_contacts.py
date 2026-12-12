"""Synthetic-data tests for contact naming of WhatsApp chats (no real contacts)."""
import json
import sqlite3
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import whatsapp_contacts as wc  # noqa: E402
import whatsapp_export_md as exp  # noqa: E402

T0 = 1_700_000_000_000


def test_normalise_numbers():
    assert wc.normalise("+34 612 34 56 78") == "34612345678"
    assert wc.normalise("0034612345678") == "34612345678"
    assert wc.normalise("612-34-56-78") == "34612345678"
    assert wc.normalise("34612345678") == "34612345678"
    assert wc.normalise("+1 (555) 010-9999") == "15550109999"
    assert wc.normalise("123") is None


def test_parse_vcard_21_quoted_printable_and_folding(tmp_path):
    vcf = (
        "BEGIN:VCARD\r\nVERSION:2.1\r\n"
        "FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Jos=C3=A9 =\r\nEjemplo\r\n"
        "TEL;CELL:612 34 56 78\r\nEND:VCARD\r\n"
        "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Prueba;Ana;;;\r\n"
        "item1.TEL;TYPE=CELL:+44 7700 900\r\n 123\r\nEND:VCARD\r\n"
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Sin Telefono\r\nEND:VCARD\r\n"
    )
    cards = list(wc.parse_vcards(vcf))
    assert cards == [("José Ejemplo", ["612 34 56 78"]), ("Ana Prueba", ["+44 7700 900123"])]
    src = tmp_path / "a.vcf"
    src.write_text(vcf, encoding="utf-8")
    out = tmp_path / "contacts.json"
    wc.main([str(out), str(src)])
    assert json.loads(out.read_text(encoding="utf-8")) == {"34612345678": "José Ejemplo",
                                                            "447700900123": "Ana Prueba"}
    assert out.stat().st_mode & 0o777 == 0o600


def db_with_lid(tmp_path):
    path = tmp_path / "msgstore.db"
    c = sqlite3.connect(path)
    c.executescript("""
    create table jid(_id integer primary key, raw_string text, user text);
    create table chat(_id integer primary key, jid_row_id int, subject text);
    create table message(_id integer primary key, chat_row_id int, from_me int,
        sender_jid_row_id int, timestamp int, message_type int, text_data text);
    create table jid_map(lid_row_id int, jid_row_id int, sort_id int);
    insert into jid values (1,'34611111111@s.whatsapp.net','34611111111'),
        (2,'987654321@lid','987654321'), (3,'1-2@g.us','1-2'), (4,'555@lid','555'),
        (5,'34622222222@s.whatsapp.net','34622222222');
    insert into jid_map values (2,1,0), (4,5,0);
    insert into chat values (1,1,null), (2,2,null), (3,3,'Familia');
    """)
    c.executemany("insert into message(chat_row_id,from_me,sender_jid_row_id,timestamp,message_type,text_data)"
                  " values (?,?,?,?,?,?)",
                  [(1, 0, 0, T0, 0, "antes"), (2, 0, 0, T0 + 1000, 0, "despues"),
                   (3, 0, 4, T0, 0, "hola grupo"), (3, 1, 0, T0 + 1, 0, "hola")])
    c.commit()
    return path


def test_lid_chat_merged_and_named(tmp_path):
    db = db_with_lid(tmp_path)
    contacts = tmp_path / "contacts.json"
    contacts.write_text(json.dumps({"34611111111": "Persona Uno", "34622222222": "Persona Dos"}))
    out = tmp_path / "chats"
    out.mkdir()
    (out / "+987654321_987654321.md").write_text("old")  # stale file from a previous export
    exp.main(str(db), str(out), str(contacts))
    names = sorted(p.name for p in out.glob("*.md"))
    assert names == ["Familia_1-2.md", "Persona Uno_34611111111.md"]
    one = (out / "Persona Uno_34611111111.md").read_text(encoding="utf-8")
    assert one.index("antes") < one.index("despues")  # both chats in one file, in order
    assert "jid: '34611111111@s.whatsapp.net'" in one and "messages: 2" in one
    group = (out / "Familia_1-2.md").read_text(encoding="utf-8")
    assert "Persona Dos: hola grupo" in group and "Yo: hola" in group


def test_without_contacts_numbers_are_shown(tmp_path):
    db = db_with_lid(tmp_path)
    out = tmp_path / "chats"
    exp.main(str(db), str(out))
    assert sorted(p.name for p in out.glob("*.md")) == ["+34611111111_34611111111.md", "Familia_1-2.md"]
    assert "+34622222222: hola grupo" in (out / "Familia_1-2.md").read_text(encoding="utf-8")


def test_days_index(tmp_path):
    db = db_with_lid(tmp_path)
    contacts = tmp_path / "contacts.json"
    contacts.write_text(json.dumps({"34622222222": "Persona Dos"}))
    days = tmp_path / "dias"
    (days / "1999").mkdir(parents=True)
    (days / "1999" / "1999-01-01.json").write_text("{}")  # stale
    exp.main(str(db), str(tmp_path / "chats"), str(contacts), days_dir=str(days))
    files = sorted(p.relative_to(days).as_posix() for p in days.rglob("*.json"))
    assert len(files) == 1 and files[0].startswith("2023/")
    data = json.loads((days / files[0]).read_text(encoding="utf-8"))
    by_chat = {c["chat"]: c for c in data["chats"]}
    assert by_chat["Familia"]["group"] is True and by_chat["Familia"]["messages"] == 2
    assert any("Persona Dos: hola grupo" in line for line in by_chat["Familia"]["lines"])
    assert by_chat["+34611111111"]["messages"] == 2
    mtime = (days / files[0]).stat().st_mtime_ns
    exp.main(str(db), str(tmp_path / "chats"), str(contacts), days_dir=str(days))
    assert (days / files[0]).stat().st_mtime_ns == mtime  # unchanged -> not rewritten
