#!/usr/bin/env python3
"""
knowledge_promoter.py — the canonical knowledge-promotion log writer
(F-R, 02.12 full audit P2; wave W-FR-METRICS-0312, dev_1796282463440).

The 02.12 audit found metric #5 (knowledge promotion rate) had no data
source (the audit: the knowledge-promoter channel was absent, M5 ran on
a proxy): a K(+) in the telemetry journal claimed a promotion but no
artifact recorded WHAT was promoted. This channel closes the gap: one
JSONL entry per promotion of
a piece of knowledge into an L2+ artifact (learn note, ADR,
skill-reference, spec, plain note).

Channel contract (Rule #72, registered in and_os/etc/var_retention.json
BEFORE the first write):
  - path: and_os/var/knowledge_promotion.jsonl (append-only JSONL)
  - entry: {"date": "YYYY-MM-DD", "source": enum, "target":
    vault-relative path} + optional "task" / "level" / "note"
  - limit: 500 entries in the live file; at the cap the oldest 250 are
    MOVED (never burned, Rule #53) to
    ~/.and_os/archive/knowledge_promotion/promotion_YYYYMM.jsonl
    (named by the run month, the telemetry_compact house pattern)

Gates:
  - Rule #21: record() refuses a target that does not exist on disk —
    the path is only logged after the on-disk check.
  - zero silent exceptions: a malformed JSONL line raises in
    load_entries (data damage must surface, not be skipped).

Usage:
  python3 knowledge_promoter.py record --source learn --target and_os/.../note.md \
      [--task WAVE-ID] [--level L2] [--note "..."]
  python3 knowledge_promoter.py list [--json] [--window N]
  python3 knowledge_promoter.py rotate [--dry-run]
"""

import argparse
import fcntl
import json
import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
from datetime import date, timedelta
from pathlib import Path

_VAULT_ROOT = str(Path(__file__).resolve().parents[2])
PROMO_REL = os.path.join("and_os", "var", "knowledge_promotion.jsonl")
LOCK_REL = os.path.join("and_os", "var", "locks", "knowledge_promotion.lock")
DEFAULT_ARCHIVE_DIR = os.path.join(
    os.path.expanduser("~"), ".and_os", "archive", "knowledge_promotion")
SOURCES = ("learn", "adr", "skill-reference", "spec", "note")
LEVELS = ("L2", "L3")
MAX_ENTRIES = 500
KEEP_ENTRIES = 250


def promotion_path(vault_root):
    return os.path.join(vault_root, PROMO_REL)


def _lock_path(vault_root):
    return os.path.join(vault_root, LOCK_REL)


def load_entries(vault_root):
    """All entries, in file order. A malformed line is data damage:
    it raises (zero silent exceptions)."""
    path = promotion_path(vault_root)
    if not os.path.exists(path):
        return []
    entries = []
    with open(path, "r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict) or \
                        not {"date", "source", "target"} <= set(entry):
                    raise ValueError("missing date/source/target keys")
            except (json.JSONDecodeError, ValueError) as err:
                raise ValueError(
                    "knowledge_promotion.jsonl line %d is malformed: %s"
                    % (line_no, err))
            entries.append(entry)
    return entries


def _atomic_write_lines(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(line + "\n")
    os.replace(tmp, path)


def maybe_rotate(vault_root, archive_root=None, dry_run=False,
                 max_entries=MAX_ENTRIES, keep=KEEP_ENTRIES):
    """Rotate the live file when it reaches the cap. Rule #53: the
    oldest entries are appended to the monthly archive file FIRST, then
    the live file is rewritten with the remainder — nothing is lost."""
    archive_root = archive_root or DEFAULT_ARCHIVE_DIR
    entries = load_entries(vault_root)
    n = len(entries)
    if n < max_entries:
        return {"rotated": 0, "archive_path": None, "dry_run": dry_run,
                "entries": n}
    to_move = entries[:n - keep]
    if dry_run:
        return {"rotated": len(to_move), "archive_path": None,
                "dry_run": True, "entries": n}
    stamp = date.today().strftime("%Y%m")
    os.makedirs(archive_root, exist_ok=True)
    archive_path = os.path.join(archive_root, "promotion_%s.jsonl" % stamp)
    with open(archive_path, "a", encoding="utf-8") as handle:
        for entry in to_move:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    _atomic_write_lines(promotion_path(vault_root),
                        [json.dumps(e, ensure_ascii=False)
                         for e in entries[n - keep:]])
    return {"rotated": len(to_move), "archive_path": archive_path,
            "dry_run": False, "entries": n - len(to_move)}


def record_entry(vault_root, entry, archive_root=None, auto_rotate=True):
    """Validate and append one promotion entry. Returns the record.

    Raises ValueError on schema violation or an absent target (Rule #21).
    """
    source = entry.get("source")
    target = entry.get("target")
    if source not in SOURCES:
        raise ValueError("invalid --source %r: expected one of %s"
                         % (source, ", ".join(SOURCES)))
    if not target:
        raise ValueError("target (the promoted artifact path) is required")
    if os.path.isabs(target) or ".." in target.split("/"):
        raise ValueError("target must be a vault-relative path: %r" % target)
    if not os.path.isfile(os.path.join(vault_root, target)):
        raise ValueError(
            "target does not exist on disk: %s "
            "(Rule #21: the path is only logged after the on-disk check)"
            % target)
    level = entry.get("level")
    if level is not None and level not in LEVELS:
        raise ValueError("invalid --level %r: expected one of %s"
                         % (level, ", ".join(LEVELS)))
    record = {"date": date.today().isoformat(), "source": source,
              "target": target}
    for key in ("task", "level", "note"):
        if entry.get(key) is not None:
            record[key] = entry[key]

    if auto_rotate:
        maybe_rotate(vault_root, archive_root)

    path = promotion_path(vault_root)
    lock = _lock_path(vault_root)
    os.makedirs(os.path.dirname(lock), exist_ok=True)
    with open(lock, "w") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            existing = load_entries(vault_root)
            _atomic_write_lines(
                path,
                [json.dumps(e, ensure_ascii=False) for e in existing]
                + [json.dumps(record, ensure_ascii=False)])
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    return record


def _filter_window(entries, window):
    if not window:
        return entries
    start = date.today() - timedelta(days=window - 1)
    return [e for e in entries
            if date.fromisoformat(e["date"]) >= start]


def main():
    parser = argparse.ArgumentParser(
        description="The canonical knowledge-promotion log (F-R wave)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record", help="log one promotion")
    p_rec.add_argument("--source", required=True, choices=SOURCES)
    p_rec.add_argument("--target", required=True,
                       help="the vault-relative path of the promoted artifact")
    p_rec.add_argument("--task", default=None,
                       help="the telemetry task name / wave id that produced it")
    p_rec.add_argument("--level", default=None, choices=LEVELS)
    p_rec.add_argument("--note", default=None)
    p_rec.add_argument("--vault-root", default=_VAULT_ROOT)
    p_rec.add_argument("--archive-root", default=None)

    p_list = sub.add_parser("list", help="read the log (read-only)")
    p_list.add_argument("--json", action="store_true",
                        help="the raw JSONL (one entry per line)")
    p_list.add_argument("--window", type=int, default=None,
                        help="only the last N days")
    p_list.add_argument("--vault-root", default=_VAULT_ROOT)

    p_rot = sub.add_parser("rotate", help="force a rotation")
    p_rot.add_argument("--dry-run", action="store_true")
    p_rot.add_argument("--vault-root", default=_VAULT_ROOT)
    p_rot.add_argument("--archive-root", default=None)

    args = parser.parse_args()
    entry = None
    try:
        if args.cmd == "record":
            entry = record_entry(
                args.vault_root,
                {"source": args.source, "target": args.target,
                 "task": args.task, "level": args.level, "note": args.note},
                archive_root=args.archive_root)
        elif args.cmd == "list":
            entries = _filter_window(load_entries(args.vault_root),
                                     args.window)
            if args.json:
                for e in entries:
                    print(json.dumps(e, ensure_ascii=False))
            else:
                for e in entries:
                    print("%s | %-14s | %-40s | %s | %s"
                          % (e["date"], e["source"], e["target"],
                             e.get("task", "-"), e.get("level", "-")))
        else:  # rotate
            entry = maybe_rotate(args.vault_root, args.archive_root,
                                 dry_run=args.dry_run)
    except (ValueError, OSError) as err:
        sys.stderr.write("[knowledge_promoter] ERROR: %s\n" % err)
        return 1
    if entry is not None:
        print(json.dumps(entry, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
