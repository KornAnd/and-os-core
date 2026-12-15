#!/usr/bin/env python3
"""quick_db_io.py — the single atomic writer for the quick-knowledge DB
(audit M-M5, 13.14).

BEFORE: the C-01 atomic-write standard (temp in the same directory +
fsync + JSON re-validation + os.replace — the memory_dream Phase-4
idiom) was followed by memory_dream._write_db but NOT by the daily
canary/learn writers (memory_canary cleanup, continuous_learner
insert) — plain open(path, "w"). A crash mid-write truncated
Clippings/quick_knowledge_db.json and the entries were PERMANENTLY
lost from the retrievable layer (the dream re-indexes only the
engineers zone).

One helper, every writer: a crash at ANY point before the swap leaves
the previous db byte-intact; a corrupt serialization is caught by the
re-validation and never reaches the live path. The temp file is
pid-suffixed and cleaned up on every failure path (loudly — an orphan
temp is a visible, warnable defect).
"""

import json
import os
import sys


def write_quick_db(db_path: str, payload) -> None:
    """Atomically replace `db_path` with `payload` (JSON-serializable).

    Raises on any failure BEFORE the swap (the caller reports); the
    previous file is never left truncated.
    """
    tmp_path = f"{db_path}.tmp.{os.getpid()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        # Validate the FULL payload in the temp file before the swap.
        with open(tmp_path, "r", encoding="utf-8") as fh:
            json.load(fh)
        os.replace(tmp_path, db_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as err:
                print(f"[quick_db_io] warning: orphan temp not removed "
                      f"({tmp_path}): {err}", file=sys.stderr)