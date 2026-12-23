"""omi_nutrition.py: slot rules, one-plate cap and caching, with a fake model (synthetic data)."""
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import omi_nutrition as on  # noqa: E402


def m(time, meal, items, conf="alta"):
    return {"time": time, "meal": meal, "items": items, "confidence": conf, "evidence": "x", "conversation": "c"}


class Fake:
    def __init__(self, est):
        self.est, self.calls = est, 0

    def converse(self, **kw):
        self.calls += 1
        return {"output": {"message": {"content": [{"text": json.dumps(self.est)}]}}}


EST = {"title": "Lentejas", "kcal": 450, "protein_g": 22, "carbs_g": 60, "fat_g": 8, "alcoholic_drinks": 0, "caffeine_mg": 0}


def test_slots_follow_the_household_rules():
    slots = on.slots_for_day([
        m("14:30", "comida", ["lentejas"]),
        m("14:35", "comida", ["Lentejas", "fruta"]),             # merged, no duplicate item
        m("21:00", "cena", ["pizza"], "media"),                  # dinner needs a clear detection
        m("16:00", "picoteo", ["tarta"]),                        # afternoon snack: not kept
        m("08:10", "bebida", ["café con leche"], "media"),       # morning, media is enough
        m("09:00", "desayuno", ["tostada"], "baja"),             # low confidence: dropped
    ])
    assert [(s["slot"], s["time"], s["items"]) for s in slots] == [
        ("mañana", "08:10", ["café con leche"]), ("comida", "14:30", ["lentejas", "fruta"])]


def test_estimate_cached_and_weekday_plate_cap(tmp_path):
    food = tmp_path / "comidas/2026"
    food.mkdir(parents=True)
    (food / "2026-11-30.json").write_text(json.dumps({"date": "2026-11-30", "meals": [m("14:30", "comida", ["cocido"])]}))
    big = dict(EST, kcal=2000)
    client = Fake(big)
    out = tmp_path / "nutricion"
    assert on.run(tmp_path / "comidas", out, client) == 1
    e = json.loads((out / "2026/2026-11-30.json").read_text(encoding="utf-8"))["entries"][0]   # a Monday
    assert e["kcal"] == on.WEEKDAY_PLATE_MAX_KCAL and e["slot"] == "comida" and e["items"] == ["cocido"]
    assert on.run(tmp_path / "comidas", out, client) == 0 and client.calls == 1


def test_weekend_is_not_capped_and_bad_answers_are_skipped(tmp_path):
    food = tmp_path / "comidas/2026"
    food.mkdir(parents=True)
    (food / "2026-11-29.json").write_text(json.dumps({"date": "2026-11-29", "meals": [m("14:30", "comida", ["paella"])]}))
    out = tmp_path / "nutricion"
    on.run(tmp_path / "comidas", out, Fake(dict(EST, kcal=1500)))
    assert json.loads((out / "2026/2026-11-29.json").read_text())["entries"][0]["kcal"] == 1500
    bad = tmp_path / "o2"
    on.run(tmp_path / "comidas", bad, Fake({"title": "x", "kcal": 99999}))
    assert not list(bad.glob("*/*.json"))
