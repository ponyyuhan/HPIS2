"""Validate demo/data/devices against PLAN-v3 §2.

    .venv-demo/bin/python -m demo.corpus.devices.validate [--no-embed-check]

Checks: record schema and canonical field values, ids 1..N in line order, dates
inside 2024-01-01 → 2026-11-20 18:00 +08:00, photo files (JPEG size, long side
960 / 360, byte counts), exact weekly/monthly aggregates (recomputed), car battery
and odometer continuity, the finer watch / car records against the records they
come from (hourly activity adds up to the day, readings inside their hour, one
blood-oxygen record per night, stand reminders; parking stays, locks, status
snapshots against the trips and charging sessions), embedding shapes / norms / row
alignment (re-encodes a sample), presets schema and every gold fact present in an
evidence record, file sizes (≤ 90 MB each), stats.json. Exits non-zero on any error.
"""

from __future__ import annotations

import bisect
import datetime as dt
import json
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from demo.corpus.devices import car as carmod
from demo.corpus.devices import sport as sportmod
from demo.corpus.devices.common import AS_OF, END, OUT, START, read_jsonl

ERR: list[str] = []
WARN: list[str] = []
LO = dt.datetime(START.year, START.month, START.day, tzinfo=dt.timezone(dt.timedelta(hours=8)))
BASE_ACTIVITIES = {"跑步", "骑行", "游泳", "步行", "羽毛球", "力量训练", "睡眠", "日常"}
ACTIVITIES = BASE_ACTIVITIES | {"周报", "月报"} | set(sportmod.FINE_ACTIVITIES)
EVENTS = set(carmod.BASE_EVENTS) | {"周报", "月报"} | set(carmod.FINE_EVENTS)
FIELD_KEYS = {"photo": {"year", "month", "country", "city", "type", "trip"},
              "sport": {"year", "month", "activity"}, "car": {"year", "month", "event", "city"}}
DEVICE = {"photo": "phone", "sport": "watch", "car": "car"}


def err(msg: str) -> None:
    ERR.append(msg)


def jpeg_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return w, h
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg = struct.unpack(">H", data[i + 2 : i + 4])[0]
        i += 2 + seg
    raise ValueError("no SOF marker")


def check_common(kind: str, recs: list[dict]) -> None:
    if [r.get("id") for r in recs] != list(range(1, len(recs) + 1)):
        err(f"{kind}: ids are not 1..N in line order")
    for r in recs:
        rid = f"{kind}#{r.get('id')}"
        for k in ("id", "kind", "device", "date", "title", "text", "fields"):
            if k not in r:
                err(f"{rid}: missing {k}")
        if r.get("kind") != kind or r.get("device") != DEVICE[kind]:
            err(f"{rid}: kind/device {r.get('kind')}/{r.get('device')}")
        try:
            t = dt.datetime.fromisoformat(r["date"])
            if t.tzinfo is None:
                err(f"{rid}: date without offset")
            elif not (LO <= t <= AS_OF):
                err(f"{rid}: date {r['date']} outside the period")
        except Exception as e:  # noqa: BLE001
            err(f"{rid}: bad date {r.get('date')}: {e}")
            continue
        f = r.get("fields") or {}
        if set(f) != FIELD_KEYS[kind]:
            err(f"{rid}: fields keys {sorted(f)}")
        if any(not isinstance(v, str) or not v.strip() for v in f.values()):
            err(f"{rid}: empty or non-string field value {f}")
        if f.get("year") != r["date"][:4] or f.get("month") != r["date"][:7]:
            err(f"{rid}: year/month {f.get('year')}/{f.get('month')} vs date {r['date']}")
        if len(r.get("text", "")) < 20:
            err(f"{rid}: text too short")


def check_photos(recs: list[dict]) -> None:
    total = 0
    for r in recs:
        rid = f"photo#{r['id']}"
        for k in ("file", "thumb", "width", "height", "bytes", "place", "caption", "tags", "source"):
            if k not in r:
                err(f"{rid}: missing {k}")
        p, th = OUT / r["file"], OUT / r["thumb"]
        if r["file"] != f"photos/img/{r['id']}.jpg" or r["thumb"] != f"photos/thumb/{r['id']}.jpg":
            err(f"{rid}: unexpected paths {r['file']} {r['thumb']}")
        if not p.exists() or not th.exists():
            err(f"{rid}: image file missing")
            continue
        w, h = jpeg_size(p)
        tw, thh = jpeg_size(th)
        if (w, h) != (r["width"], r["height"]) or max(w, h) != 960:
            err(f"{rid}: size {w}x{h} vs record {r['width']}x{r['height']}")
        if max(tw, thh) != 360:
            err(f"{rid}: thumb size {tw}x{thh}")
        if p.stat().st_size != r["bytes"]:
            err(f"{rid}: bytes {r['bytes']} vs file {p.stat().st_size}")
        total += p.stat().st_size + th.stat().st_size
        pl = r["place"]
        if set(pl) != {"name", "lat", "lon", "country", "city"} or pl["country"] != r["fields"]["country"] or \
                pl["city"] != r["fields"]["city"]:
            err(f"{rid}: place {pl}")
        if not (-90 <= pl["lat"] <= 90 and -180 <= pl["lon"] <= 180):
            err(f"{rid}: lat/lon {pl}")
        s = r["source"]
        if not {"dataset", "id", "photographer", "url"} <= set(s) or not s["url"].startswith("https://unsplash.com/"):
            err(f"{rid}: source {s}")
        if not r["caption"] or r["caption"] not in r["text"]:
            err(f"{rid}: caption missing from text")
        if not r["tags"] or not all(isinstance(t, str) and t for t in r["tags"]):
            err(f"{rid}: tags {r['tags']}")
        off = r["date"][-6:]
        want = {"德国": "+02:00", "韩国": "+09:00", "日本": "+09:00", "中国": "+08:00"}[r["fields"]["country"]]
        if off != want:
            err(f"{rid}: offset {off} for {r['fields']['country']}")
    ids = Counter(r["source"]["id"] for r in recs)
    dup = [k for k, v in ids.items() if v > 1]
    if dup:
        err(f"photo: duplicate source photos {dup[:5]}")
    att = set((OUT / "photos" / "ATTRIBUTION.md").read_text("utf-8").splitlines())
    for r in recs:  # one table row per photo: id, file, photographer, Unsplash page
        s = r["source"]
        if f"| {r['id']} | `{r['file']}` | {s['photographer'].replace('|', '/')} | {s['url']} |" not in att:
            err(f"photo#{r['id']}: not in ATTRIBUTION.md")
    if total > 150_000_000:  # 1,000+ photos at ~120 KB (960 px) + ~17 KB (thumb) each
        WARN.append(f"photo images total {total / 1e6:.1f} MB (> 150 MB target)")
    print(f"[validate] photo: {len(recs)} records, images {total / 1e6:.1f} MB")


def _same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        return abs(float(a) - float(b)) < 1e-6
    return a == b


def check_sport(recs: list[dict]) -> None:
    base = [r for r in recs if r["activity"] in BASE_ACTIVITIES]
    for r in recs:
        if r["activity"] not in ACTIVITIES or r["fields"]["activity"] != r["activity"]:
            err(f"sport#{r['id']}: activity {r['activity']}")
        if not isinstance(r.get("metrics"), dict) or not all(
                isinstance(v, (int, float, type(None))) and not isinstance(v, bool) for v in r["metrics"].values()):
            err(f"sport#{r['id']}: metrics must be numbers")
    regen = sportmod.summaries(base)
    got = [r for r in recs if r["activity"] in ("周报", "月报")]
    if len(regen) != len(got):
        err(f"sport: {len(got)} summaries, recomputed {len(regen)}")
    for a, b in zip(sorted(got, key=lambda r: (r["date"], r["activity"])),
                    sorted(regen, key=lambda r: (r["date"], r["activity"]))):
        if a["text"] != b["text"] or any(not _same(a["metrics"][k], b["metrics"][k]) for k in b["metrics"]) \
                or a.get("detail") != b.get("detail"):
            err(f"sport#{a['id']}: summary differs from recomputation ({a['title']})")
    print(f"[validate] sport: {len(recs)} records, {len(got)} summaries recomputed exactly"
          if len(regen) == len(got) else "[validate] sport: summary count mismatch")
    check_sport_fine(recs)


def check_sport_fine(recs: list[dict]) -> None:
    """Hourly activity adds up to the day's 日常 record; readings and reminders agree with their hour."""
    if not any(r["activity"] in sportmod.FINE_ACTIVITIES for r in recs):
        print("[validate] sport: no finer records (data built before 每小时活动 etc.); their checks skipped")
        return
    daily = {r["date"][:10]: r for r in recs if r["activity"] == "日常"}
    hours: dict[str, list[dict]] = defaultdict(list)
    for r in recs:
        if r["activity"] == "每小时活动":
            hours[r["detail"]["day"]].append(r)
            if r["date"][:10] != r["detail"]["day"]:
                err(f"sport#{r['id']}: hourly record dated {r['date']} for day {r['detail']['day']}")
    for day in daily:
        if day not in hours:
            err(f"sport: no hourly activity for {day}")
    for day, hs in hours.items():
        if len({h["detail"]["hour"] for h in hs}) != len(hs):
            err(f"sport: {day} has an hour twice")
        d = daily.get(day)
        if d is None:
            if day != END.isoformat():
                err(f"sport: hourly activity for {day} without a 日常 record")
            continue
        m = d["metrics"]
        for key, dkey in (("steps", "steps"), ("active_kcal", "active_kcal"), ("exercise_min", "exercise_min"),
                          ("floors", "floors")):
            got = sum(h["metrics"][key] for h in hs)
            if got != m[dkey]:
                err(f"sport#{d['id']}: hourly {key} add up to {got}, the day says {m[dkey]}")
        if round(sum(h["metrics"]["distance_km"] for h in hs) * 100) != round(m["distance_km"] * 100):
            err(f"sport#{d['id']}: hourly distance does not add up to {m['distance_km']}")
        if sum(h["metrics"]["stood"] for h in hs) != m["stand_hours"]:
            err(f"sport#{d['id']}: {sum(h['metrics']['stood'] for h in hs)} stood hours vs {m['stand_hours']}")
        if min(h["metrics"]["min_hr"] for h in hs) < m["resting_hr"]:
            err(f"sport#{d['id']}: an hour's lowest heart rate is below the resting heart rate")
        for h in hs:
            hm_ = h["metrics"]
            if not hm_["min_hr"] <= hm_["avg_hr"] <= hm_["max_hr"]:
                err(f"sport#{h['id']}: heart rate min/avg/max out of order")
    by_hour = {(h["detail"]["day"], h["detail"]["hour"]): h for hs in hours.values() for h in hs}

    def hour_of(r: dict) -> dict | None:
        return by_hour.get((r["date"][:10], r["date"][11:13] + ":00"))

    n_read = n_stand = 0
    for r in recs:
        if r["activity"] == "心率测量" or (r["activity"] == "血氧" and "hr" in r["metrics"]):
            h = hour_of(r)
            vals = [r["metrics"][k] for k in ("hr", "hr_2min") if k in r["metrics"]]
            if h is None or any(not h["metrics"]["min_hr"] <= v <= h["metrics"]["max_hr"] for v in vals):
                err(f"sport#{r['id']}: heart-rate reading outside its hour ({r['title']})")
            n_read += 1
        elif r["activity"] == "站立提醒":
            h = hour_of(r)
            if h is None or h["metrics"]["stood"] != r["metrics"]["completed"] and r["metrics"]["completed"]:
                err(f"sport#{r['id']}: stand reminder completed but the hour has no standing")
                continue
            if not r["metrics"]["completed"] and h["metrics"]["stood"]:
                err(f"sport#{r['id']}: stand reminder not completed but the hour says stood")
            so_far = sum(x["metrics"]["stood"] for x in hours[h["detail"]["day"]]
                         if x["detail"]["hour"] <= h["detail"]["hour"])
            if r["metrics"]["stood_hours_today"] != so_far:
                err(f"sport#{r['id']}: stand reminder counts {r['metrics']['stood_hours_today']} stood hours, "
                    f"the hours say {so_far}")
            n_stand += 1
    sleeps = {r["date"]: r for r in recs if r["activity"] == "睡眠"}
    nights = [r for r in recs if r["activity"] == "血氧" and r["detail"].get("type") == "睡眠"]
    if len(nights) != len(sleeps):
        err(f"sport: {len(nights)} nightly blood-oxygen records for {len(sleeps)} nights")
    for r in nights:
        wake = (dt.datetime.fromisoformat(r["date"]) - dt.timedelta(minutes=1)).isoformat(timespec="seconds")
        s = sleeps.get(wake)
        if s is None or (s["detail"]["bedtime"], s["detail"]["wake"]) != (r["detail"]["bedtime"], r["detail"]["wake"]):
            err(f"sport#{r['id']}: blood oxygen does not match a night's sleep")
    print(f"[validate] sport fine: {sum(map(len, hours.values()))} hourly records over {len(hours)} days add up; "
          f"{n_read} heart-rate readings, {n_stand} stand reminders, {len(nights)} nights of blood oxygen checked")


def check_car(recs: list[dict]) -> None:
    for r in recs:
        if r["event"] not in EVENTS or r["fields"]["event"] != r["event"]:
            err(f"car#{r['id']}: event {r['event']}")
        for k in ("from", "to", "distance_km", "duration_min", "energy_kwh"):
            if k not in r:
                err(f"car#{r['id']}: missing {k}")
    trips = [r for r in recs if r["event"] in ("行程", "充电")]
    soc, odo = None, None
    for r in trips:
        if r["event"] == "行程":
            if soc is not None and abs(r["soc_start"] - soc) > 1:
                err(f"car#{r['id']}: SOC jumps {soc} -> {r['soc_start']}")
            if odo is not None and r["odometer_km"] < odo - 0.5:
                err(f"car#{r['id']}: odometer goes back")
            soc, odo = r["soc_end"], r["odometer_km"]
        else:
            if soc is not None and abs(r["soc_start"] - soc) > 1:
                err(f"car#{r['id']}: charge SOC jumps {soc} -> {r['soc_start']}")
            soc = r["soc_end"]
    prev_to = None
    for r in [r for r in recs if r["event"] == "行程"]:
        if prev_to and prev_to != r["from"] and "服务区" not in prev_to:
            err(f"car#{r['id']}: starts at {r['from']} but the car was at {prev_to}")
        prev_to = r["to"]
    base = [r for r in recs if r["event"] in carmod.BASE_EVENTS]
    regen = carmod.summaries(base)
    got = [r for r in recs if r["event"] in ("周报", "月报")]
    if len(regen) != len(got):
        err(f"car: {len(got)} summaries, recomputed {len(regen)}")
    for a, b in zip(sorted(got, key=lambda r: (r["date"], r["event"])),
                    sorted(regen, key=lambda r: (r["date"], r["event"]))):
        if a["text"] != b["text"] or a["metrics"] != b["metrics"] or a.get("detail") != b.get("detail"):
            err(f"car#{a['id']}: summary differs from recomputation ({a['title']})")
    for r in recs:
        if "metrics" in r and not all(isinstance(v, (int, float, type(None))) and not isinstance(v, bool)
                                      for v in r["metrics"].values()):
            err(f"car#{r['id']}: metrics must be numbers")
    print(f"[validate] car: {len(recs)} records, {len(got)} summaries recomputed exactly")
    check_car_fine(recs)


def check_car_fine(recs: list[dict]) -> None:
    """Parking stays, locks, status snapshots, charging progress and scores agree with the trips and charges."""
    if not any(r["event"] in carmod.FINE_EVENTS for r in recs):
        print("[validate] car: no telematics records (data built before 车况 etc.); their checks skipped")
        return
    def T(r: dict) -> dt.datetime:
        return dt.datetime.fromisoformat(r["date"])

    def iso_s(t: dt.datetime) -> str:
        return t.isoformat(timespec="seconds")

    trips = [r for r in recs if r["event"] == "行程"]
    t0 = [T(r) for r in trips]
    t1 = [t + dt.timedelta(minutes=r["duration_min"]) for t, r in zip(t0, trips)]
    charges = [r for r in recs if r["event"] == "充电"]
    c0 = [T(r) for r in charges]
    home = carmod.HOME

    def parked_at(t: dt.datetime) -> tuple[int, str | None]:
        """(index of the last drive started by t, place where the car stands; None while driving)."""
        i = bisect.bisect_right(t0, t) - 1
        if i >= 0 and t < t1[i]:
            return i, None
        return i, trips[i]["to"] if i >= 0 else home

    def parked_soc(t: dt.datetime, i: int) -> tuple[str, int, int]:
        """(state, lowest, highest charge level) while parked after drive i (or before the first drive)."""
        since = t1[i] if i >= 0 else None
        want = trips[i]["soc_end"] if i >= 0 else trips[0]["soc_start"]
        j = bisect.bisect_right(c0, t) - 1
        if j >= 0 and (since is None or c0[j] >= since):
            c = charges[j]
            if t < c0[j] + dt.timedelta(minutes=c["duration_min"]):
                return "充电", c["soc_start"] - 1, c["soc_end"] + 1
            return "停放", c["soc_end"], c["soc_end"]
        return "停放", want, want

    arrivals = {iso_s(t): i for i, t in enumerate(t1)}
    n = Counter()
    for r in recs:
        ev, rid = r["event"], f"car#{r['id']}"
        if ev in carmod.FINE_EVENTS:
            n[ev] += 1
        if ev == "停车记录":
            d = r["detail"]
            i = arrivals.get(d["arrive"])
            if i is None or trips[i]["to"] != d["location"] or r["date"] != d["arrive"]:
                err(f"{rid}: parking stay does not start where a drive ends")
                continue
            nxt = iso_s(t0[i + 1]) if i + 1 < len(trips) else None
            if d["depart"] != nxt or r["metrics"]["soc_start"] != trips[i]["soc_end"] or \
                    (nxt and r["metrics"]["soc_end"] != trips[i + 1]["soc_start"]):
                err(f"{rid}: parking stay does not end with the next drive (time or charge level)")
        elif ev == "车锁":
            i, place = parked_at(T(r))
            if place is None or place != r["detail"]["location"]:
                err(f"{rid}: lock event while driving or at the wrong place ({r['detail']['location']} / {place})")
                continue
            _, lo, hi = parked_soc(T(r), i)
            want_odo = trips[i]["odometer_km"] if i >= 0 else carmod.ODO_START
            if not lo - 1 <= r["metrics"]["soc"] <= hi + 1 or r["metrics"]["odometer_km"] != want_odo:
                err(f"{rid}: lock event charge level / odometer disagree with the trips")
        elif ev == "车况":
            t = T(r)
            i, place = parked_at(t)
            soc, odo, state = r["metrics"]["soc"], r["metrics"]["odometer_km"], r["detail"]["state"]
            if place is None:
                lo, hi = sorted((trips[i]["soc_end"], trips[i]["soc_start"]))
                prev_odo = trips[i - 1]["odometer_km"] if i > 0 else carmod.ODO_START
                if state != "行驶" or not lo - 1 <= soc <= hi + 1 or not prev_odo - 1 <= odo <= trips[i]["odometer_km"]:
                    err(f"{rid}: snapshot while driving disagrees with the drive")
                continue
            want_state, lo, hi = parked_soc(t, i)
            want_odo = trips[i]["odometer_km"] if i >= 0 else carmod.ODO_START
            ok = state == want_state and lo <= soc <= hi
            if not ok or odo != want_odo or r["detail"]["location"] != place:
                err(f"{rid}: snapshot disagrees with the trips and charges ({r['text'][:60]})")
        elif ev == "充电进度":
            j = bisect.bisect_right(c0, T(r)) - 1
            c = charges[j] if j >= 0 else None
            if c is None or c["station"] != r["detail"]["station"] or \
                    not c["soc_start"] <= r["metrics"]["soc"] <= c["soc_end"] or \
                    T(r) >= c0[j] + dt.timedelta(minutes=c["duration_min"]):
                err(f"{rid}: charging progress outside its session")
        elif ev == "驾驶评分":
            i = bisect.bisect_left(t0, dt.datetime.fromisoformat(r["detail"]["trip_start"]))
            tr = trips[i] if i < len(trips) else None
            if tr is None or tr["date"] != r["detail"]["trip_start"] or \
                    abs(r["metrics"]["kwh_per_100km"] - tr["energy_kwh"] / tr["distance_km"] * 100) > 0.051:
                err(f"{rid}: driving score does not match its drive")
    locks = [r for r in recs if r["event"] == "车锁"]
    for a, b in zip(locks, locks[1:]):
        if a["metrics"]["locked"] == b["metrics"]["locked"]:
            err(f"car#{b['id']}: two {'上锁' if b['metrics']['locked'] else '解锁'} in a row")
    for r in recs:  # every low-tyre reminder shows on the self-check or tyre reading of that drive
        if r["event"] == "提醒" and r.get("kind_detail") == "胎压偏低":
            wheel = carmod.LOW_RE.search(r["text"]).group(1)
            t = T(r).replace(hour=0, minute=0)
            seen = any(x["event"] in ("车辆自检", "胎压监测") and f"{wheel}轮胎压" in x["text"] and "偏低" in x["text"]
                       and t <= T(x) <= t + dt.timedelta(days=4) for x in recs)
            if not seen:
                err(f"car#{r['id']}: low tyre reminder without a matching tyre reading")
    print("[validate] car fine: " + ", ".join(f"{k} {v}" for k, v in sorted(n.items(), key=lambda kv: -kv[1]))
          + " checked against the trips and charging sessions")


def check_embeddings(kind: str, recs: list[dict], sample: bool) -> None:
    f32, meta_p = OUT / f"embeddings_{kind}.f32", OUT / f"embeddings_{kind}.json"
    if not f32.exists() or not meta_p.exists():
        err(f"{kind}: embeddings missing")
        return
    meta = json.loads(meta_p.read_text("utf-8"))
    if not {"model", "dim", "count", "text"} <= set(meta) or meta["dim"] != 512 or meta["count"] != len(recs):
        err(f"{kind}: embeddings meta {meta}")
    if f32.stat().st_size != len(recs) * 512 * 4:
        err(f"{kind}: embeddings size {f32.stat().st_size} != {len(recs)}*512*4")
        return
    v = np.fromfile(f32, dtype="<f4").reshape(-1, 512)
    norms = np.linalg.norm(v, axis=1)
    if not np.all(np.abs(norms - 1) < 1e-3):
        err(f"{kind}: embeddings not L2-normalised (min {norms.min():.4f}, max {norms.max():.4f})")
    if sample:
        from demo.corpus.devices.embed import embed_text
        from demo.embed import Embedder

        rng = np.random.default_rng(7)
        idx = sorted(set(rng.choice(len(recs), size=min(24, len(recs)), replace=False).tolist()))
        enc = Embedder().encode_docs([embed_text(recs[i]) for i in idx])
        cos = (enc * v[idx]).sum(axis=1)
        if cos.min() < 0.999:
            err(f"{kind}: embedding rows do not match their records (min cos {cos.min():.4f})")
    print(f"[validate] {kind}: embeddings {v.shape}, norms {norms.min():.4f}–{norms.max():.4f}")


def check_presets(data: dict[str, list[dict]]) -> None:
    presets = json.loads((OUT / "presets.json").read_text("utf-8"))
    ids = [p["id"] for p in presets]
    for need in ("photo_germany", "photo_korea", "sport_month", "car_month"):
        if need not in ids:
            err(f"presets: missing {need}")
    if len(presets) < 4 or len(set(ids)) != len(ids):
        err("presets: need ≥ 4 unique presets")
    for p in presets:
        for k in ("id", "chip", "kind", "device", "question", "plan", "gold", "evidence_ids"):
            if k not in p:
                err(f"preset {p.get('id')}: missing {k}")
        if DEVICE.get(p["kind"]) != p["device"]:
            err(f"preset {p['id']}: kind/device")
        plan = p["plan"]
        for k in ("kind", "countries", "cities", "trips", "types", "date_from", "date_to", "semantic"):
            if k not in plan:
                err(f"preset {p['id']}: plan missing {k}")
        recs = {r["id"]: r for r in data[p["kind"]]}
        ev = p["evidence_ids"]
        if not ev or any(i not in recs for i in ev) or ev != p["gold"].get("evidence_ids"):
            err(f"preset {p['id']}: bad evidence ids")
            continue
        texts = [recs[i]["text"] + " " + recs[i]["title"] for i in ev]
        for f in p["gold"]["facts"]:
            if not f.get("match") or not any(m in t for m in f["match"] for t in texts):
                err(f"preset {p['id']}: fact {f['label']}={f['value']} not found in evidence ({f['match']})")
        # evidence must satisfy the plan's filters
        for i in ev:
            r = recs[i]
            fl = r["fields"]
            if plan["countries"] and fl.get("country") not in plan["countries"]:
                err(f"preset {p['id']}: evidence {i} country {fl.get('country')}")
            if plan["cities"] and fl.get("city") not in plan["cities"]:
                err(f"preset {p['id']}: evidence {i} city {fl.get('city')}")
            if plan.get("activities") and fl.get("activity") not in plan["activities"]:
                err(f"preset {p['id']}: evidence {i} activity {fl.get('activity')}")
            if plan.get("events") and fl.get("event") not in plan["events"]:
                err(f"preset {p['id']}: evidence {i} event {fl.get('event')}")
            if plan["types"] and fl.get("type") not in plan["types"]:
                err(f"preset {p['id']}: evidence {i} type {fl.get('type')}")
            d = r["date"][:10]
            if plan["date_from"] and d < plan["date_from"] or plan["date_to"] and d > plan["date_to"]:
                err(f"preset {p['id']}: evidence {i} date {d} outside plan window")
    print(f"[validate] presets: {len(presets)} ({', '.join(ids)})")


def retrieval_report(data: dict[str, list[dict]]) -> None:
    """Informational: plan filters + query embedding -> where the evidence lands in the ranking."""
    from demo.embed import Embedder

    emb = Embedder()
    presets = json.loads((OUT / "presets.json").read_text("utf-8"))
    for p in presets:
        recs = data[p["kind"]]
        vecs = np.fromfile(OUT / f"embeddings_{p['kind']}.f32", dtype="<f4").reshape(-1, 512)
        plan = p["plan"]
        keep = []
        for i, r in enumerate(recs):
            f = r["fields"]
            d = r["date"][:10]
            if plan["countries"] and f.get("country") not in plan["countries"]:
                continue
            if plan["cities"] and f.get("city") not in plan["cities"]:
                continue
            if plan["types"] and f.get("type") not in plan["types"]:
                continue
            if plan.get("activities") and f.get("activity") not in plan["activities"]:
                continue
            if plan.get("events") and f.get("event") not in plan["events"]:
                continue
            if plan["date_from"] and d < plan["date_from"] or plan["date_to"] and d > plan["date_to"]:
                continue
            keep.append(i)
        q = emb.encode_query(p["question"])
        order = sorted(keep, key=lambda i: -float(vecs[i] @ q))
        top = [recs[i]["id"] for i in order[:10]]
        ev = set(p["evidence_ids"])
        hit = len(ev & set(top))
        print(f"[validate] retrieval {p['id']}: {len(keep)} candidates after filters, "
              f"{hit}/{min(len(ev), 10)} evidence in top-10; top-3: "
              + " | ".join(recs[i]["title"] for i in order[:3]))


def check_sizes_and_stats(data: dict[str, list[dict]]) -> None:
    for p in OUT.rglob("*"):
        if p.is_file() and p.stat().st_size > 90_000_000:
            err(f"{p}: larger than 90 MB")
        if p.is_file() and p.name.startswith("._"):
            err(f"{p}: macOS sidecar file")
    stats = json.loads((OUT / "stats.json").read_text("utf-8"))
    for kind, recs in data.items():
        k = stats["kinds"][kind]
        if k["records"] != len(recs) or k["jsonl_bytes"] != (OUT / f"{kind}.jsonl").stat().st_size:
            err(f"stats: {kind} counts/bytes out of date")
        if k["date_range"] != [min(r["date"] for r in recs), max(r["date"] for r in recs)]:
            err(f"stats: {kind} date range out of date")


def main() -> None:
    sample = "--no-embed-check" not in sys.argv
    data = {k: read_jsonl(OUT / f"{k}.jsonl") for k in ("photo", "sport", "car")}
    for k, recs in data.items():
        check_common(k, recs)
    check_photos(data["photo"])
    check_sport(data["sport"])
    check_car(data["car"])
    for k, recs in data.items():
        check_embeddings(k, recs, sample)
    check_presets(data)
    check_sizes_and_stats(data)
    if sample and not ERR:
        retrieval_report(data)
    for w in WARN:
        print("[validate] WARN", w)
    if ERR:
        for e in ERR[:60]:
            print("[validate] ERROR", e)
        print(f"[validate] {len(ERR)} errors")
        sys.exit(1)
    print("[validate] OK")


if __name__ == "__main__":
    main()
