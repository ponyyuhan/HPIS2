"""Stage 6 (photos): refresh the photo presets and the photo part of stats.json after the album grew.

    .venv-demo/bin/python -m demo.corpus.devices.photo_presets

presets.py writes every preset and the whole stats.json, but the watch and car presets in
presets.json were tuned by hand afterwards and belong to the watch / car data. This step
only touches the photo side: the photo presets (photo_germany, photo_korea,
photo_seoul_night, photo_sakura) are read off the current photo.jsonl by
presets.photo_presets() and replace the old ones in place; stats.json gets a new photo
entry and ``llm_append`` (calls and cost of this build cache's captions, i.e. the
candidates captioned for photo_build.py --append). Every other preset and stats entry
stays as it is. Run it after embed.py (stats.json counts the embedding bytes).
"""

from __future__ import annotations

import json

from demo.corpus.devices import presets as device_presets
from demo.corpus.devices.common import OUT, read_jsonl, write_json
from demo.corpus.devices.photo_caption import MODEL, total_cost


def main() -> None:
    photos = read_jsonl(OUT / "photo.jsonl")
    fresh = {p["id"]: p for p in device_presets.photo_presets(photos)}
    path = OUT / "presets.json"
    presets = json.loads(path.read_text("utf-8"))
    out = [fresh.pop(p["id"], p) if p.get("kind") == "photo" else p for p in presets]
    out += list(fresh.values())  # a photo preset the old file did not have
    write_json(path, out)
    for p in out:
        if p.get("kind") == "photo":
            print(f"[photo_presets] {p['id']}: {len(p['gold']['facts'])} facts, {len(p['evidence_ids'])} evidence")

    stats_path = OUT / "stats.json"
    stats = json.loads(stats_path.read_text("utf-8"))
    stats["kinds"]["photo"] = device_presets.build_stats()["kinds"]["photo"]
    n, usd = total_cost(MODEL)
    if n:
        stats["llm_append"] = {"model": MODEL, "purpose": "photo captions of the candidates added for the larger "
                               "album (photo_build.py --append)", "calls": n, "usd": round(usd, 4)}
    write_json(stats_path, stats)
    k = stats["kinds"]["photo"]
    print(f"[photo_presets] stats: {k['records']} photos, images {k['image_bytes'] / 1e6:.1f} MB + thumbs "
          f"{k['thumb_bytes'] / 1e6:.1f} MB; captions {stats.get('llm', {}).get('calls')} + {n} calls")


if __name__ == "__main__":
    main()
