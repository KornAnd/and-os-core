#!/usr/bin/env python3
"""
memory_canary.py — R1 Memory Effectiveness Canary (guide-analysis, 22.11).
Part of AnD os v1.10.0 (and_os/bin/).

The memory pipeline has six stages (captured -> stored -> indexed ->
retrievable -> injected -> effective). Rule #13 verifies only the first
three; this canary proves store-to-retrieve end to end on the LIVE
mechanisms: a synthetic record is sown through the real store path
(continuous_learner.record_learned_pattern) and must be retrieved through
the real retrieval path (quick_find.search_knowledge), then the artifacts
are cleaned up (note -> .trash per Rule #53, quick_db entry removed).

A failed canary = the memory layer is populated but not effective
("memory theater") - it is a red line in quick_verify Phase 7.

Usage:
  python3 memory_canary.py            # JSON report to stdout (--help for the contract)
  python3 memory_canary.py --keep     # skip cleanup (debug only)
"""

import argparse
import json
import os
import secrets
import shutil
import sys

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SCRIPT_DIR, os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Bare imports (domain idiom): the canary must work both as a direct script
# (SCRIPT_DIR on path) and as and_os.bin.memory_canary (vault root on path).
from continuous_learner import record_learned_pattern  # noqa: E402
from continuous_learner import VAULT_ROOT as CANARY_VAULT_ROOT  # noqa: E402
from quick_find import search_knowledge  # noqa: E402


def _remove_quick_db_entry(db_path, token):
    """Removes the canary entry from the quick index (returns errors list)."""
    errors = []
    if not os.path.exists(db_path):
        return errors
    try:
        with open(db_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as err:
        return [f"quick_db unreadable: {err}"]
    removed = False
    try:
        if isinstance(data, list):
            before = len(data)
            data = [e for e in data if token not in e.get("title", "")]
            removed = len(data) < before
        elif isinstance(data, dict) and isinstance(data.get("articles"), list):
            before = len(data["articles"])
            data["articles"] = [e for e in data["articles"]
                                if token not in e.get("title", "")]
            data["total_count"] = len(data["articles"])
            removed = len(data["articles"]) < before
        if removed:
            # M-M5 (audit 13.14): the atomic quick_db writer — a crash
            # mid-write used to truncate the db (entries PERMANENTLY
            # lost from the retrievable layer).
            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from quick_db_io import write_quick_db
            write_quick_db(db_path, data)
    except (OSError, TypeError) as err:
        errors.append(f"quick_db cleanup failed: {err}")
    if not removed and not errors:
        errors.append("canary entry not found in quick_db (store stage failed?)")
    return errors


def run_memory_canary(vault_root=None, db_path=None, keep=False) -> dict:
    """Runs the deterministic store-to-retrieve canary. Returns a report dict."""
    root = vault_root or CANARY_VAULT_ROOT
    index_db = os.path.join(root, "Clippings", "quick_knowledge_db.json")
    search_db = db_path or index_db  # override only for fault-injection tests
    token = f"ANDOS_CANARY_{secrets.token_hex(6).upper()}"
    report = {
        "status": "fail",
        "token": token,
        "stored": False,
        "retrieved": False,
        "rank": None,
        "cleaned_up": False,
        "errors": [],
    }

    # Stage: captured -> stored -> indexed (real store path)
    try:
        store_res = record_learned_pattern(
            topic=f"Memory Canary Probe {token}",
            domain="core",
            problem=f"Canary problem marker {token}",
            solution=f"Canary solution marker {token}",
            source="memory_canary",
            vault_root=root,
        )
    except (OSError, ValueError) as err:
        report["errors"].append(f"store stage failed: {err}")
        return report
    report["stored"] = store_res.get("status") == "ok"
    note_path = store_res.get("note_path", "")
    if not report["stored"]:
        report["errors"].append(f"store stage: {store_res.get('message', 'unknown')}")
        return report

    # Stage: indexed -> retrievable (real retrieval path)
    try:
        hits = search_knowledge(query=token, limit=8, db_path=search_db)
    except (OSError, ValueError) as err:
        report["errors"].append(f"retrieval stage failed: {err}")
        hits = []
    rank = next((i + 1 for i, h in enumerate(hits) if token in h.get("title", "")), None)
    report["retrieved"] = rank is not None
    report["rank"] = rank
    if rank is None:
        report["errors"].append(
            "retrieval stage: canary not found by search_knowledge "
            "(memory populated but not effective)")

    # Cleanup: note -> .trash (Rule #53), quick_db entry removed.
    if not keep:
        cleanup_errors = []
        if note_path and os.path.exists(note_path):
            trash_dir = os.path.join(root, ".trash")
            try:
                os.makedirs(trash_dir, exist_ok=True)
                shutil.move(note_path, os.path.join(trash_dir, os.path.basename(note_path)))
            except (OSError, shutil.Error) as err:
                cleanup_errors.append(f"note cleanup failed: {err}")
        cleanup_errors.extend(_remove_quick_db_entry(index_db, token))
        report["errors"].extend(cleanup_errors)
        report["cleaned_up"] = not cleanup_errors
    else:
        report["cleaned_up"] = False
        report["errors"].append("cleanup skipped (--keep, debug only)")

    report["status"] = "pass" if (report["retrieved"] and (keep or report["cleaned_up"])) \
        else "fail"
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="R1 recall effectiveness canary: deterministic "
                    "sow-and-retrieve proof over the live knowledge pipeline")
    parser.add_argument("--keep", action="store_true",
                        help="Skip cleanup, keep the canary artifacts (debug only)")
    args = parser.parse_args()
    res = run_memory_canary(keep=args.keep)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["status"] == "pass" else 1)


if __name__ == "__main__":
    main()
