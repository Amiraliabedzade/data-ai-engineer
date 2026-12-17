#!/usr/bin/env python3
"""Usage: python run.py corpus/ [--out out]

1. reads every file in the corpus folder,
2. writes raw extractions (one JSON per document, with provenance) to <out>/raw/,
3. rebuilds the SQLite database <out>/entities.db from those JSON files.
Running it twice gives the same result (raw files are overwritten, DB is rebuilt).
"""
import argparse
import json
import sys
from pathlib import Path

from src.builddb import build
from src.extract import extract_document
from src.readers import read_any


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("corpus")
    ap.add_argument("--out", default="out")
    args = ap.parse_args()
    corpus, out = Path(args.corpus), Path(args.out)
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for old in raw.glob("*.json"):          # no stale files from a previous run
        old.unlink()
    files = sorted(p for p in corpus.iterdir() if p.is_file() and not p.name.startswith("."))
    for p in files:
        doc = extract_document(p.name, read_any(p))
        (raw / (p.stem + ".json")).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf8")
        n = {}
        for r in doc["extractions"]:
            n[r["type"]] = n.get(r["type"], 0) + 1
        print(f"{p.name:12} {doc['kind']:28} {doc['status']:14} {n}")
    counts = build(raw, out / "entities.db")
    print("\nSQLite:", out / "entities.db", counts)


if __name__ == "__main__":
    sys.exit(main())
