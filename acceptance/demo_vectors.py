"""Benchmark datasets from the demo's own data (raw float32 matrices for `acceptance.run --dataset`).

    python -m acceptance.demo_vectors --out DIR

Writes two files of 512-d bge-small-zh-v1.5 vectors:

- ``devices-<N>x512.f32``: the phone photos, watch records and car records (demo/data/devices/)
- ``alldata-<M>x512.f32``: the same plus every mail (demo/data/embeddings.f32)

Rows are shuffled with a fixed seed, so the held-out rows that `acceptance.run` uses as queries
and warm-ups (the last ``queries + warmups`` rows) are a mix of every kind rather than the
newest car records. The run then inserts the other rows (``--rows <total - 544>`` for 512
queries and 32 warm-ups), as in the earlier business-vector check.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "demo" / "data"
DIM = 512


def matrix(path: Path, meta: Path) -> np.ndarray:
    info = json.loads(meta.read_text("utf-8"))
    dim = int(info.get("dim") or DIM)
    if dim != DIM:
        raise SystemExit(f"{path.name}: expected {DIM}-d vectors, found {dim}")
    m = np.fromfile(path, dtype="<f4").reshape(-1, dim)
    count = info.get("count")
    if count is not None and len(m) != int(count):
        raise SystemExit(f"{path.name}: {len(m)} rows, its metadata says {count}")
    return m


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--seed", type=int, default=20261201)
    p.add_argument("--held", type=int, default=544, help="rows acceptance.run holds out (queries + warm-ups)")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    dev = DATA / "devices"
    parts = {k: matrix(dev / f"embeddings_{k}.f32", dev / f"embeddings_{k}.json") for k in ("photo", "sport", "car")}
    mail = matrix(DATA / "embeddings.f32", DATA / "embeddings.json")
    rng = np.random.default_rng(args.seed)
    for name, blocks in (("devices", list(parts.values())), ("alldata", [mail, *parts.values()])):
        m = np.concatenate(blocks)
        m = m[rng.permutation(len(m))]
        path = args.out / f"{name}-{len(m)}x{DIM}.f32"
        m.astype("<f4").tofile(path)
        sizes = " + ".join(f"{len(b):,}" for b in blocks)
        print(f"{path.name}: {sizes} = {len(m):,} rows -> --rows {len(m) - args.held}")


if __name__ == "__main__":
    main()
