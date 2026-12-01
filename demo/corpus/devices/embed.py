"""Embeddings for the device records: demo/data/devices/embeddings_{kind}.f32 + .json.

    .venv-demo/bin/python -m demo.corpus.devices.embed [photo sport car]

Uses the repository's own model (demo.embed: BAAI/bge-small-zh-v1.5, ONNX, CPU,
CLS pooling, L2-normalised, 512-d), document side (no query prefix).
Row i = line i of {kind}.jsonl (record id i+1), little-endian float32, C order.

Vectors are cached by text (sha1 of ``embed_text``) in ``$HPIS_DEVICES_BUILD/cache/embed/``, so a
rebuild encodes only the records whose text is new, and every other record keeps its vector bit for
bit. The cache is seeded from pairs of ``{kind}.jsonl`` + ``embeddings_{kind}.f32`` that still belong
together (the output folder, and the repository's demo/data/devices when the output is elsewhere),
after re-encoding a sample of their rows to make sure.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time

import numpy as np

from demo.corpus.devices.common import BUILD, OUT, ROOT, read_jsonl, write_json
from demo.embed import DIM, MODEL_ID, ONNX_REPO, QUERY_PREFIX, Embedder

CACHE = BUILD / "cache" / "embed"
REPO_DEVICES = ROOT / "demo" / "data" / "devices"

RECIPES = {
    "photo": "title + caption + '拍摄地点：' country city place.name + '拍摄时间：' 年月日与时段 + '行程：' trip "
             "+ '类别：' type + '标签：' tags",
    "sport": "title + text (date, place, activity and all numbers as written in the record)",
    "car": "title + text (date, from/to or station, distance, energy, charging and summary numbers as written)",
}


def _period(hour: int) -> str:
    if hour < 5:
        return "深夜"
    if hour < 9:
        return "清晨"
    if hour < 12:
        return "上午"
    if hour < 14:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 20:
        return "傍晚"
    return "夜晚"


def embed_text(rec: dict) -> str:
    kind = rec["kind"]
    if kind == "photo":
        p = rec["place"]
        d = rec["date"]
        y, m, day, hh = int(d[:4]), int(d[5:7]), int(d[8:10]), int(d[11:13])
        where = p["city"] if p["country"] == "中国" else f"{p['country']} {p['city']}"
        return "\n".join([
            rec["title"],
            rec["caption"],
            f"拍摄地点：{where} {p['name']}",
            f"拍摄时间：{y}年{m}月{day}日 {_period(hh)}",
            f"行程：{rec['fields']['trip']}",
            f"类别：{rec['fields']['type']}；标签：{'、'.join(rec['tags'])}",
        ])
    return f"{rec['title']}\n{rec['text']}"


def text_key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


class VectorCache:
    """text sha1 -> float32 vector for one kind, kept in ``CACHE/{kind}.keys`` + ``{kind}.f32`` (+ ``.json``)."""

    def __init__(self, kind: str):
        self.kind = kind
        self.keys_path, self.vec_path, self.meta_path = (CACHE / f"{kind}.keys", CACHE / f"{kind}.f32",
                                                         CACHE / f"{kind}.json")
        self.vecs: dict[str, np.ndarray] = {}
        self.dirty = False
        try:
            meta = json.loads(self.meta_path.read_text("utf-8"))
            keys = self.keys_path.read_text("utf-8").split()
            raw = np.fromfile(self.vec_path, dtype="<f4")
        except (OSError, ValueError):
            return
        if meta.get("model") == MODEL_ID and meta.get("dim") == DIM and raw.size == len(keys) * DIM:
            self.vecs = dict(zip(keys, raw.reshape(-1, DIM)))

    def __contains__(self, key: str) -> bool:
        return key in self.vecs

    def put(self, key: str, vec: np.ndarray) -> None:
        self.vecs[key] = np.asarray(vec, dtype=np.float32)
        self.dirty = True

    def seed(self, emb: Embedder) -> None:
        """Adopt the vectors of existing jsonl + f32 pairs that still match (sampled re-encoding)."""
        seen = set()
        for folder in (OUT, REPO_DEVICES):
            if folder.resolve() in seen:
                continue
            seen.add(folder.resolve())
            jl, f32, meta_p = folder / f"{self.kind}.jsonl", folder / f"embeddings_{self.kind}.f32", \
                folder / f"embeddings_{self.kind}.json"
            if not (jl.exists() and f32.exists() and meta_p.exists()):
                continue
            meta = json.loads(meta_p.read_text("utf-8"))
            recs = read_jsonl(jl)
            if meta.get("model") != MODEL_ID or meta.get("dim") != DIM or meta.get("count") != len(recs) \
                    or f32.stat().st_size != len(recs) * DIM * 4:
                continue  # e.g. the output folder after the builder rewrote the jsonl
            texts = [embed_text(r) for r in recs]
            keys = [text_key(t) for t in texts]
            missing = [i for i, k in enumerate(keys) if k not in self.vecs]
            if not missing:
                continue
            vecs = np.fromfile(f32, dtype="<f4").reshape(-1, DIM)
            pick = sorted(set(np.random.default_rng(11).choice(len(recs), size=min(32, len(recs)),
                                                               replace=False).tolist()))
            cos = (emb.encode_docs([texts[i] for i in pick]) * vecs[pick]).sum(axis=1)
            if cos.min() < 0.999:
                print(f"[embed] {self.kind}: {folder} vectors do not match their records; not used", flush=True)
                continue
            for i in missing:
                self.put(keys[i], vecs[i])
            print(f"[embed] {self.kind}: {len(missing)} vectors adopted from {folder}", flush=True)

    def save(self) -> None:
        if not self.dirty:
            return
        CACHE.mkdir(parents=True, exist_ok=True)
        keys = list(self.vecs)
        tmp = self.vec_path.with_suffix(".f32.tmp")
        np.asarray([self.vecs[k] for k in keys], dtype="<f4").reshape(-1, DIM).tofile(tmp)
        tmp.replace(self.vec_path)
        self.keys_path.write_text("\n".join(keys) + "\n", "utf-8")
        write_json(self.meta_path, {"model": MODEL_ID, "dim": DIM, "count": len(keys), "key": "sha1(embed_text)"})
        self.dirty = False


def build(kind: str, emb: Embedder | None = None) -> dict:
    recs = read_jsonl(OUT / f"{kind}.jsonl")
    assert [r["id"] for r in recs] == list(range(1, len(recs) + 1)), f"{kind}: ids must be 1..N in line order"
    texts = [embed_text(r) for r in recs]
    keys = [text_key(t) for t in texts]
    emb = emb or Embedder()
    t0 = time.time()
    cache = VectorCache(kind)
    if any(k not in cache for k in keys):
        cache.seed(emb)
    todo = {k: t for k, t in zip(keys, texts) if k not in cache}
    if todo:
        print(f"[embed] {kind}: encoding {len(todo)} new texts ({len(recs) - len(todo)} records cached)", flush=True)
        for k, v in zip(todo, emb.encode_docs(list(todo.values()))):
            cache.put(k, v)
    cache.save()
    vecs = np.asarray([cache.vecs[k] for k in keys], dtype=np.float32)
    assert vecs.shape == (len(recs), DIM)
    tmp = OUT / f"embeddings_{kind}.f32.tmp"
    vecs.astype("<f4").tofile(tmp)
    tmp.replace(OUT / f"embeddings_{kind}.f32")
    meta = {
        "model": MODEL_ID, "dim": DIM, "count": len(recs), "text": RECIPES[kind],
        "onnx": ONNX_REPO, "dtype": "float32", "normalized": True, "pooling": "CLS",
        "layout": f"row i = line i of {kind}.jsonl (record id i+1), little-endian float32, C order",
        "builder": "demo.corpus.devices.embed.embed_text", "query_prefix": QUERY_PREFIX,
        "seconds": round(time.time() - t0, 1),
    }
    write_json(OUT / f"embeddings_{kind}.json", meta)
    print(f"[embed] {kind}: {len(recs)} x {DIM} in {meta['seconds']}s", flush=True)
    return meta


def main() -> None:
    kinds = sys.argv[1:] or ["photo", "sport", "car"]
    emb = Embedder()
    for k in kinds:
        if (OUT / f"{k}.jsonl").exists():
            build(k, emb)
        else:
            print(f"[embed] skip {k}: no {k}.jsonl", file=sys.stderr)


if __name__ == "__main__":
    main()
