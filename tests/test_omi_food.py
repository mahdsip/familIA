"""omi_food.py with a fake Bedrock client (no network, no AWS, synthetic conversations)."""
import json
import sys
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import omi_food as of  # noqa: E402

CONV = """---
title: 'Comida en casa'
date: '2026-11-29'
time: '14:10'
---
# Comida en casa
## Resumen
x
## Transcripción
- **Yo** (00:01): Hoy hemos comido lentejas y de postre fruta.
- **Persona 1** (00:05): Qué rico.
"""
NOFOOD = CONV.replace("lentejas", "nada").replace("comido", "hecho").replace("postre fruta", "deberes").replace("rico", "bien")


class Fake:
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def converse(self, **kw):
        self.calls += 1
        assert "instrucción" in kw["system"][0]["text"]
        return {"output": {"message": {"content": [{"text": self.answer}]}}}


GOOD = json.dumps({"meals": [
    {"meal": "comida", "items": ["lentejas", "fruta"], "status": "consumido", "confidence": "alta", "evidence": "hemos comido lentejas"},
    {"meal": "bebida", "items": ["agua"], "status": "oferta", "confidence": "alta", "evidence": "¿quieres agua?"},  # offer: dropped
    {"meal": "cena", "items": ["pan"], "status": "consumido", "confidence": "baja", "evidence": "pan"},        # doubtful: dropped
    {"meal": "otra cosa", "items": ["x"], "evidence": "y"},      # unknown meal type: dropped
    {"meal": "cena", "items": [], "evidence": "y"},              # no items: dropped
    {"meal": "cena", "items": ["pan"], "evidence": ""},          # no evidence: dropped
]})


def setup(tmp_path, files):
    for name, text in files.items():
        p = tmp_path / "omi/conversaciones/2026/11" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path / "omi", tmp_path / "comidas"


def test_prefilter_and_parse():
    meta, tr = of.parse_conversation(CONV)
    assert meta["time"] == "14:10" and tr.startswith("- **Yo**")
    assert of.mentions_food(tr) and not of.mentions_food(of.parse_conversation(NOFOOD)[1])


def test_extracts_validates_and_caches(tmp_path):
    omi, out = setup(tmp_path, {"2026-11-29_a1.md": CONV, "2026-11-30_b2.md": NOFOOD})
    client = Fake(GOOD)
    assert of.run(omi, out, client) == 1 and client.calls == 1       # the no-food one is never sent
    data = json.loads((out / "2026/2026-11-29.json").read_text(encoding="utf-8"))
    assert data["meals"] == [{"time": "14:10", "conversation": "a1", "meal": "comida", "items": ["lentejas", "fruta"],
                              "confidence": "alta", "evidence": "hemos comido lentejas"}]
    assert not (out / "2026/2026-11-30.json").exists()
    assert of.run(omi, out, client) == 0 and client.calls == 1       # cached: no second call


def test_changed_transcript_is_analysed_again_and_empty_removes_file(tmp_path):
    omi, out = setup(tmp_path, {"2026-11-29_a1.md": CONV})
    of.run(omi, out, Fake(GOOD))
    (omi / "conversaciones/2026/11/2026-11-29_a1.md").write_text(CONV.replace("lentejas", "arroz"), encoding="utf-8")
    again = Fake('{"meals": []}')
    of.run(omi, out, again)
    assert again.calls == 1 and not (out / "2026/2026-11-29.json").exists()


def test_cap_and_bad_answers_keep_existing_files(tmp_path):
    omi, out = setup(tmp_path, {"2026-11-29_a1.md": CONV})
    of.run(omi, out, Fake(GOOD))
    (omi / "conversaciones/2026/11/2026-11-29_a1.md").write_text(CONV.replace("lentejas", "arroz"), encoding="utf-8")
    of.run(omi, out, Fake(GOOD), max_calls=0)                         # over budget: previous file stays
    assert (out / "2026/2026-11-29.json").exists()
    of.run(omi, out, Fake("sin json"))                                # unusable answer: stays, retried later
    assert (out / "2026/2026-11-29.json").exists()


def test_days_window(tmp_path):
    omi, out = setup(tmp_path, {"2026-11-29_a1.md": CONV})
    client = Fake(GOOD)
    of.run(omi, out, client, days=3, today=date(2026, 12, 20))
    assert client.calls == 0
