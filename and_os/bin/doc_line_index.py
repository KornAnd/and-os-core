#!/usr/bin/env python3
"""
doc_line_index.py — SSoT doc line index (guide-analysis T10, 22.11; S7, 23.11).

Builds a machine-readable line index for the SSoT documents that are too
large to load whole (strictly more than 200 lines): .opencode/rules.md,
SYSTEM.md, and the large SKILL.md files. Each indexed doc carries its total
line count, its sha256, and a section map (markdown header -> start/end
line) that is code-fence aware: a '#' line inside a ``` fence is NOT a
header. The index is the "read the file at line N" surface for headerless
content (tables, code blocks).

Freshness contract (the gate the quick verify phase 11 runs): verify
recomputes the source hashes and re-derives the doc set; any drift (edited,
deleted, or a newly-qualified doc) is RED. A stale index is a defect on
purpose — the rebuild is an explicit act, not a silent side effect of
verify (unlike the rules index, which has an auto-heal compiler).

CLI:
  doc_line_index.py build    (default) — write and_os/etc/doc_line_index.json
  doc_line_index.py verify   — freshness gate, exit 0 fresh / 1 stale-missing
"""

import argparse
import glob
import hashlib
import json
import os
import re
import sys
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VAULT_ROOT_DEFAULT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))

INDEX_REL = os.path.join("and_os", "etc", "doc_line_index.json")
LINE_THRESHOLD = 200        # docs with STRICTLY more lines are indexed
MAX_INDEX_BYTES = 256 * 1024  # Rule #72 class: bounded channel, checked pre-write
DEFAULT_DOC_GLOBS = (
    ".opencode/rules.md",
    "SYSTEM.md",
    "and_os/lib/skills/*/SKILL.md",
)

HEADER_RE = re.compile(r"^(#{1,6})\s+(.*)$")
FENCE_RE = re.compile(r"^(```|~~~)")


def _extract_sections(lines):
    """Code-fence-aware markdown section map: [{header, level, line, end}].

    `line` is 1-based inclusive; `end` is the last line of the section
    (the line before the next header, or the file end).
    """
    headers = []
    in_fence = False
    fence_marker = None
    for idx, raw in enumerate(lines, start=1):
        fence = FENCE_RE.match(raw.strip())
        if fence:
            marker = fence.group(1)
            if not in_fence:
                in_fence, fence_marker = True, marker
            elif marker == fence_marker:
                in_fence, fence_marker = False, None
            continue
        if in_fence:
            continue
        m = HEADER_RE.match(raw)
        if m:
            headers.append({"level": len(m.group(1)),
                            "header": raw.rstrip(),
                            "line": idx,
                            "end": None})
    total = len(lines)
    for pos, h in enumerate(headers):
        h["end"] = (headers[pos + 1]["line"] - 1
                    if pos + 1 < len(headers) else total)
    return headers


def _discover_docs(vault_root, doc_globs=DEFAULT_DOC_GLOBS):
    """The SSoT doc set: vault-relative paths, sorted, deduplicated."""
    found = set()
    for pattern in doc_globs:
        for path in glob.glob(os.path.join(vault_root, pattern)):
            if os.path.isfile(path):
                found.add(os.path.relpath(path, vault_root))
    return sorted(found)


def build_index(vault_root, out_path=None, doc_globs=DEFAULT_DOC_GLOBS,
                threshold=LINE_THRESHOLD, max_index_bytes=MAX_INDEX_BYTES):
    """Builds the index dict for every doc over the line threshold.

    With out_path the index is written (size-policed, Rule #72 class);
    without it the dict is returned for inspection only.
    """
    docs = {}
    for rel in _discover_docs(vault_root, doc_globs):
        full = os.path.join(vault_root, rel)
        with open(full, "r", encoding="utf-8") as fh:
            text = fh.read()
        lines = text.splitlines()
        if len(lines) <= threshold:
            continue
        docs[rel] = {
            "lines": len(lines),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "sections": _extract_sections(lines),
        }
    index = {
        "version": 1,
        "built_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "line_threshold": threshold,
        "docs": docs,
    }
    serialized = json.dumps(index, ensure_ascii=False, indent=2)
    # Rule #72 class: the channel is bounded before ANY materialization,
    # with or without a write target.
    if len(serialized.encode("utf-8")) > max_index_bytes:
        raise ValueError(
            f"doc line index exceeds the size police "
            f"({len(serialized)} > {max_index_bytes} bytes); refusing an "
            f"unbounded data channel (Rule #72 class)")
    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(serialized)
    return index


def verify_freshness(vault_root, index_path=None):
    """Returns (ok, message): True only when the index matches the sources.

    RED on: missing index, a declared doc deleted, a newly-qualified doc
    not in the index, or any sha256 drift.
    """
    index_path = index_path or os.path.join(vault_root, INDEX_REL)
    if not os.path.exists(index_path):
        return False, (f"missing index {os.path.basename(index_path)} "
                       f"(run doc_line_index.py build)")
    try:
        with open(index_path, "r", encoding="utf-8") as fh:
            index = json.load(fh)
    except (OSError, ValueError) as err:
        return False, f"index unreadable: {err}"
    docs = index.get("docs", {})
    threshold = int(index.get("line_threshold", LINE_THRESHOLD))
    stale = []
    current = {}
    for rel in _discover_docs(vault_root):
        full = os.path.join(vault_root, rel)
        try:
            with open(full, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as err:
            stale.append(f"{rel}: unreadable ({err})")
            continue
        current[rel] = (hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        len(text.splitlines()))
    for rel, meta in docs.items():
        if rel not in current:
            stale.append(f"{rel}: declared in the index but no longer on disk")
        elif current[rel][0] != meta.get("sha256"):
            stale.append(f"{rel}: content drift (sha256 changed)")
    for rel, (_sha, lines) in current.items():
        if lines > threshold and rel not in docs:
            stale.append(f"{rel}: over the {threshold}-line threshold "
                         f"but not indexed")
    if stale:
        return False, "stale doc line index: " + "; ".join(stale)
    return True, f"doc line index fresh ({len(docs)} docs)"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="SSoT doc line index (T10): build/verify the "
                    "line-number surface for docs >200 lines")
    sub = parser.add_subparsers(dest="cmd")
    for name in ("build", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--vault", default=VAULT_ROOT_DEFAULT,
                       help="Vault root (default: the enclosing vault)")
        p.add_argument("--index", default=None,
                       help="Override the index path "
                            "(default and_os/etc/doc_line_index.json)")
    args = parser.parse_args()
    cmd = args.cmd or "build"
    if cmd == "build":
        index_path = args.index or os.path.join(args.vault, INDEX_REL)
        try:
            index = build_index(args.vault, out_path=index_path)
        except ValueError as err:
            print(json.dumps({"status": "error", "error": str(err)}))
            return 1
        print(json.dumps({
            "status": "ok", "command": "build",
            "docs": len(index["docs"]),
            "index": os.path.relpath(index_path, args.vault),
        }))
        return 0
    ok, msg = verify_freshness(args.vault, index_path=args.index)
    print(json.dumps({"status": "ok" if ok else "stale", "message": msg}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
