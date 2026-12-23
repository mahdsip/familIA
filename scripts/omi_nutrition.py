#!/usr/bin/env python3
"""Estimate the nutrition of the meals detected in Omi, one JSON per day.
  omi_nutrition.py FOOD_DIR OUT_DIR [--model-id ID] [--max-calls N]
Reads FOOD_DIR/YYYY/YYYY-MM-DD.json (written by omi_food.py) and writes
OUT_DIR/YYYY/YYYY-MM-DD.json with the entries worth recording in Open Wearables:
  {"date": "...", "entries": [{"slot", "time", "title", "items", "kcal", "protein_g",
                                "carbs_g", "fat_g", "alcoholic_drinks", "caffeine_mg"}]}
What is kept (the household's rules):
  comida, cena   only when the detection is clear (confidence "alta")
  mañana         anything taken before 12:00 (breakfast, coffee, a snack) with confidence "media" or better
Everything else is left out. Detections of the same slot on a day are merged.
Monday to Friday a lunch or dinner is estimated as ONE plate at most; at the
weekend as a normal serving. One model call per slot, cached by content (and
prompt) in OUT_DIR/.nutrition-cache.json. The numbers are estimates, labelled
so downstream.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

from omi_food import DEFAULT_MODEL, fold, parse_json, write_json

MORNING_END = 12  # hour
SYSTEM = (
    "Estimas la nutrición de lo que una persona dijo haber comido o bebido en una ocasión. Recibes los alimentos y si "
    "es entre semana. Responde solo con JSON: "
    '{"title":"nombre corto del plato o ingesta (máx. 60 caracteres)","kcal":entero,"protein_g":número,'
    '"carbs_g":número,"fat_g":número,"alcoholic_drinks":entero,"caffeine_mg":entero}.\n'
    "Reglas: estima una ración razonable para un adulto. En comida o cena de lunes a viernes, la persona toma como máximo "
    "UN plato: estima solo el plato principal (el más calórico de los citados), no la suma de varios platos; las bebidas "
    "no alcohólicas sin calorías no cuentan, y una bebida alcohólica sí se cuenta aparte. Los postres o extras no se "
    "suman entre semana. En fin de semana estima lo citado con raciones normales. alcoholic_drinks es el número de bebidas "
    "alcohólicas (0 si no hay) y caffeine_mg la cafeína estimada (0 si no hay). No inventes alimentos que no estén en la lista."
)
PROMPT_ID = hashlib.sha256(SYSTEM.encode("utf-8")).hexdigest()[:12]
LIMITS = {"kcal": (0, 2500), "protein_g": (0, 150), "carbs_g": (0, 300), "fat_g": (0, 150),
          "alcoholic_drinks": (0, 10), "caffeine_mg": (0, 800)}
WEEKDAY_PLATE_MAX_KCAL = 1100


def hour_of(t):
    try:
        return int(str(t).split(":")[0])
    except ValueError:
        return None


def slots_for_day(meals):
    """Merged slots (dicts: slot, time, items) that pass the household's rules."""
    slots = {}
    for m in meals:
        h = hour_of(m.get("time", ""))
        conf = m.get("confidence")
        kind = m.get("meal")
        if kind in ("comida", "cena") and conf == "alta" and h is not None and h >= MORNING_END:
            slot = kind
        elif (kind == "desayuno" or (h is not None and h < MORNING_END)) and conf in ("alta", "media"):
            slot = "mañana"
        else:
            continue
        s = slots.setdefault(slot, {"slot": slot, "time": m.get("time", ""), "items": []})
        s["time"] = min(s["time"], m.get("time", "")) if s["time"] else m.get("time", "")
        seen = {fold(i) for i in s["items"]}
        for item in m.get("items", []):
            if fold(item) not in seen:
                s["items"].append(item)
                seen.add(fold(item))
    order = {"mañana": 0, "comida": 1, "cena": 2}
    return sorted(slots.values(), key=lambda s: order[s["slot"]])


def clean_estimate(data, slot, weekday):
    if not isinstance(data, dict):
        return None
    out = {"title": str(data.get("title", "")).strip()[:60]}
    for key, (lo, hi) in LIMITS.items():
        try:
            v = float(data.get(key, 0))
        except (TypeError, ValueError):
            return None
        if not lo <= v <= hi:
            return None
        out[key] = round(v) if key in ("kcal", "alcoholic_drinks", "caffeine_mg") else round(v, 1)
    if not out["title"]:
        return None
    if weekday and slot in ("comida", "cena") and out["kcal"] > WEEKDAY_PLATE_MAX_KCAL:
        out["kcal"] = WEEKDAY_PLATE_MAX_KCAL  # one plate is never more than this
    return out


def estimate(client, model_id, slot, weekday, retries=5):
    user = json.dumps({"ocasión": slot["slot"], "entre_semana": weekday, "alimentos": slot["items"]}, ensure_ascii=False)
    for attempt in range(retries):
        try:
            resp = client.converse(modelId=model_id, system=[{"text": SYSTEM}],
                                   messages=[{"role": "user", "content": [{"text": user}]}],
                                   inferenceConfig={"maxTokens": 300, "temperature": 0})
            return clean_estimate(parse_json(resp["output"]["message"]["content"][0]["text"]), slot["slot"], weekday)
        except ValueError:
            return None
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("ThrottlingException", "ModelTimeoutException", "ServiceUnavailableException") and attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise
    return None


def run(food_dir, out_dir, client, model_id=DEFAULT_MODEL, max_calls=400):
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_file = out_dir / ".nutrition-cache.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    calls = written = removed = 0
    food_days = {p.stem: p for p in food_dir.glob("*/2*.json")}
    for day, path in sorted(food_days.items()):
        weekday = date.fromisoformat(day).weekday() < 5
        entries, incomplete = [], False
        for slot in slots_for_day(json.loads(path.read_text(encoding="utf-8")).get("meals", [])):
            key = hashlib.sha256((PROMPT_ID + json.dumps([slot["slot"], weekday, sorted(map(fold, slot["items"]))])).encode()).hexdigest()
            est = cache.get(key)
            if est is None:
                if calls >= max_calls:
                    incomplete = True
                    continue
                calls += 1
                est = estimate(client, model_id, slot, weekday)
                if est is None:
                    incomplete = True
                    continue
                cache[key] = est
            entries.append({"slot": slot["slot"], "time": slot["time"], "items": slot["items"], **est})
        target = out_dir / day[:4] / f"{day}.json"
        if entries:
            written += write_json(target, {"date": day, "entries": entries})
        elif target.exists() and not incomplete:
            target.unlink()
            removed += 1
    cache_file.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    print(f"nutrition: {calls} model call(s), {written} file(s) written, {removed} removed", file=sys.stderr)
    return calls


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("food_dir", type=Path)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--model-id", default=os.environ.get("FOOD_MODEL_ID", DEFAULT_MODEL))
    ap.add_argument("--max-calls", type=int, default=400)
    args = ap.parse_args(argv)
    import boto3
    run(args.food_dir, args.out_dir, boto3.client("bedrock-runtime", region_name=os.environ.get("FOOD_REGION", "eu-central-1")),
        args.model_id, args.max_calls)


if __name__ == "__main__":
    main()
