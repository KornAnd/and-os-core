#!/usr/bin/env python3
"""
maps_freshness_sweep.py — deterministic bulk freshness sweep for the
CONTEXT.md map corpus (W-PATH-AUDIT-1211 Ring 2.14 baseline processing,
11.12; sanctioned by the Rule #76 documented bulk-operations exception:
frontmatter backfill + declared-date sync, with machine verification).

Semantics of the bump (honesty invariant): `updated:` is set to the date
of the NEWEST content file in the mapped directory — the date of the
content the map reflects — never to 'today'. A map whose content is
current gets an honest content-date; the Ring 2.14 drift signal then
reads zero. No false 'edited today' claims.

Safety contract:
  * a map with UNREFERENCED directory files (content gap) is SKIPPED and
    reported — the sweep never edits map content, only the frontmatter;
  * every written file is machine-verified: frontmatter still parses,
    the body (everything after the closing ---) is byte-identical, the
    new date is not in the future;
  * dry-run by default; --apply writes.

Quoted dates (`updated: "2026-10-30"`, the Clippings-map convention) are
detected and preserved.
"""

import datetime
import json
import os
import re
import sys

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks.

VAULT_ROOT = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", ".."))
if VAULT_ROOT not in sys.path:
    sys.path.insert(0, VAULT_ROOT)

from and_os.lib.health_grid.maps_freshness_probe import (  # noqa: E402
    EXCLUDED_DIRS, _find_maps, _updated_date)

UPDATED_LINE_RE = re.compile(
    r"^(updated:\s*)([\"']?)(\d{4}-\d{2}-\d{2})", re.MULTILINE)
NOFM_BLOCK = """---
title: "{title}"
created: "{created}"
updated: "{updated}"
tags:
  - {tag}
---
"""


def _split_frontmatter(text):
    """Returns (head_with_delimiters_or_None, body)."""
    if not text.startswith("---"):
        return None, text
    parts = text.split("\n---", 2)
    if len(parts) < 2:
        return None, text
    # the closing delimiter consumed by the split is restored
    head = parts[0] + "\n---"
    body = text[len(head):]
    return head, body


def _content_newest(map_dir, map_path):
    # Probe-parity: the Ring 2.14 signal counts EVERY directory entry's
    # mtime (a subdirectory mtime moves when its children are added or
    # removed — a real content-change signal for the mapped zone). The
    # sweep must compute the same value or the signal never converges.
    newest = None
    for name in os.listdir(map_dir):
        if name == "CONTEXT.md" or name.startswith("."):
            continue
        candidate = os.path.join(map_dir, name)
        if not os.path.exists(candidate):
            continue
        try:
            mtime = datetime.date.fromtimestamp(os.path.getmtime(candidate))
        except OSError:
            continue
        if newest is None or mtime > newest:
            newest = mtime
    return newest


def _unreferenced_files(map_dir, text):
    gaps = []
    for name in sorted(os.listdir(map_dir)):
        if name == "CONTEXT.md" or name.startswith("."):
            continue
        candidate = os.path.join(map_dir, name)
        if not os.path.isfile(candidate):
            continue
        stem = os.path.splitext(name)[0]
        if name in text or stem in text:
            continue
        gaps.append(name)
    return gaps


def scan(vault_root=None, today=None):
    """Classifies every map: bump / backfill / gap / fresh. No writes."""
    vault_root = vault_root or VAULT_ROOT
    today = today or datetime.date.today()
    plan = {"bump": [], "backfill": [], "gap": [], "fresh": 0,
            "no_content": []}
    for map_path in _find_maps(vault_root):
        rel = os.path.relpath(map_path, vault_root)
        map_dir = os.path.dirname(map_path)
        try:
            with open(map_path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            plan["gap"].append({"map": rel, "why": "unreadable"})
            continue
        updated = _updated_date(map_path)
        if updated is not None:
            updated = updated.date()  # the probe returns datetime; dates only here
        newest = _content_newest(map_dir, map_path)
        if newest is None:
            plan["no_content"].append(rel)
            continue
        if updated is None:
            # frontmatter backfill candidate (Rule #76 documented bulk op)
            plan["backfill"].append({
                "map": rel, "content_date": newest.isoformat()})
            continue
        if (newest - updated).days > 1:
            gaps = _unreferenced_files(map_dir, text)
            if gaps:
                plan["gap"].append({"map": rel, "files": gaps[:6]})
                continue
            quoted = '"' in (UPDATED_LINE_RE.search(text).group(2) or "")
            plan["bump"].append({
                "map": rel, "was": updated.isoformat(),
                "now": newest.isoformat(), "quoted": quoted})
        else:
            plan["fresh"] += 1
    return plan


def _verify_bump(old_text, new_text, today):
    """Machine gate for a bump: exactly the updated line changed, the
    body is byte-identical, the date is not in the future."""
    if not new_text.startswith("---"):
        return False
    old_head, old_body = _split_frontmatter(old_text)
    new_head, new_body = _split_frontmatter(new_text)
    if old_body != new_body:
        return False
    old_lines = (old_head or "").splitlines()
    new_lines = (new_head or "").splitlines()
    if len(old_lines) != len(new_lines):
        return False
    changed = [i for i, (a, b) in enumerate(zip(old_lines, new_lines))
               if a != b]
    if len(changed) != 1 or not new_lines[changed[0]].startswith("updated:"):
        return False
    date_match = UPDATED_LINE_RE.search(new_head)
    if date_match is None:
        return False
    return datetime.date.fromisoformat(date_match.group(3)) <= today


def apply_plan(vault_root=None, today=None):
    vault_root = vault_root or VAULT_ROOT
    today = today or datetime.date.today()
    plan = scan(vault_root, today)
    applied = {"bumped": [], "backfilled": [], "failed": []}
    for entry in plan["bump"]:
        path = os.path.join(vault_root, entry["map"])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                old_text = fh.read()
            new_text = UPDATED_LINE_RE.sub(
                lambda m: m.group(1) + m.group(2) + entry["now"],
                old_text, count=1)
            if not _verify_bump(old_text, new_text, today):
                applied["failed"].append({"map": entry["map"],
                                          "why": "verify_bump"})
                continue
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new_text)
            applied["bumped"].append(entry["map"])
        except OSError as err:
            applied["failed"].append({"map": entry["map"], "why": str(err)})
    for entry in plan["backfill"]:
        path = os.path.join(vault_root, entry["map"])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                old_text = fh.read()
            if old_text.startswith("---"):
                applied["failed"].append({"map": entry["map"],
                                          "why": "has frontmatter?"})
                continue
            zone_tag = "system" if entry["map"].startswith(
                ("and_os/",)) else "context-map"
            # RU map-title convention via \u escapes (Rule #3: the SOURCE
            # stays ASCII; Python decodes to real Cyrillic for the .md)
            title = ("\u041a\u043e\u043d\u0442\u0435\u043a\u0441\u0442 "
                     "\u043a\u0430\u0442\u0430\u043b\u043e\u0433\u0430: "
                     + os.path.basename(os.path.dirname(path)))
            block = NOFM_BLOCK.format(
                title=title,
                created=entry["content_date"],
                updated=entry["content_date"],
                tag=zone_tag)
            new_text = block + old_text
            if not new_text.endswith(old_text):
                applied["failed"].append({"map": entry["map"],
                                          "why": "body moved"})
                continue
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new_text)
            applied["backfilled"].append(entry["map"])
        except OSError as err:
            applied["failed"].append({"map": entry["map"], "why": str(err)})
    applied["gaps"] = plan["gap"]
    applied["fresh"] = plan["fresh"]
    return applied


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--apply", action="store_true",
                        help="write the sweep (default: dry-run plan)")
    parser.add_argument("--vault", default=VAULT_ROOT)
    args = parser.parse_args()
    if args.apply:
        result = apply_plan(args.vault)
    else:
        plan = scan(args.vault)
        result = {"mode": "dry-run", "plan_counts": {
            k: (len(v) if isinstance(v, list) else v)
            for k, v in plan.items()}, **plan}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
