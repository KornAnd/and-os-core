#!/usr/bin/env python3
"""
code_line_index.py — SSoT code symbol index (T10 extension, 25.11, GO the operator).

The doc line index (doc_line_index.py, T10) gives an agent the "read the
file at line N" surface for documents; this module is the code-side
counterpart: a per-file symbol map (top-level functions/classes with line
spans + the first docstring line, one level of class methods) for every
and_os module strictly over the line threshold (300). Hot monoliths
(and_supervisor.py 1524 lines, re-read 38x in one session per Ring 2.10)
become a 40-80 line map instead of a full-file re-read — the
token-economics fix for context drift.

Freshness contract: identical to the doc index — verify recomputes source
hashes and re-derives the eligible file set; any drift (edited, deleted,
newly-qualified, or newly-unparseable) is RED. A stale index is a defect on
purpose: the rebuild is an explicit act (code_line_index.py build), not a
silent side effect of verify.

Excluded from the surface (dead copies / dependency trees / archives):
.venv, vault_shadow (stale snapshot copies of live app code — reading them
is a hallucination vector), dev_snapshots, .archive, .trash, .git,
node_modules, __pycache__, .space, .obsidian.

CLI:
  code_line_index.py build           — write and_os/etc/code_line_index.json
  code_line_index.py verify          — freshness gate, exit 0 fresh / 1 stale
  code_line_index.py show <relpath>  — print the symbol map for one module
"""

import argparse
import ast
import hashlib
import json
import os
import sys
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VAULT_ROOT_DEFAULT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))

INDEX_REL = os.path.join("and_os", "etc", "code_line_index.json")
LINE_THRESHOLD = 300          # modules with STRICTLY more lines are indexed
MAX_INDEX_BYTES = 512 * 1024  # Rule #72 class: bounded channel, checked pre-write
DOC_LINE_LIMIT = 96           # first docstring line truncation
EXCLUDED_DIRS = {".venv", "venv", "node_modules", ".trash", "Trash",
                 ".git", ".archive", ".space", ".obsidian", "__pycache__",
                 "vault_shadow", "dev_snapshots"}


def _first_doc(node, limit=DOC_LINE_LIMIT):
    """First line of the docstring (cleaned), truncated, or '' when absent."""
    doc = ast.get_docstring(node, clean=True)
    if not doc:
        return ""
    first = doc.splitlines()[0].strip()
    return first[:limit]


def _extract_symbols(tree):
    """Top-level symbol map: [{n, k, l, e, d, (m)}] — compact keys.

    k: 'f' function / async function, 'c' class. l/e: 1-based inclusive
    line span. d: first docstring line. m: [[name, line], ...] — direct
    class methods only (one level, no nested functions).
    """
    syms = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            syms.append({"n": node.name, "k": "f", "l": node.lineno,
                         "e": node.end_lineno, "d": _first_doc(node)})
        elif isinstance(node, ast.ClassDef):
            methods = [[child.name, child.lineno] for child in node.body
                       if isinstance(child, (ast.FunctionDef,
                                             ast.AsyncFunctionDef))]
            syms.append({"n": node.name, "k": "c", "l": node.lineno,
                         "e": node.end_lineno, "d": _first_doc(node),
                         "m": methods})
    return syms


def _discover_code(vault_root):
    """The code set: and_os/**/*.py, vault-relative, sorted.

    EXCLUDED_DIRS pruned in-place (dependency trees, archives, dead copies).
    """
    base = os.path.join(vault_root, "and_os")
    found = []
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
        for name in files:
            if name.endswith(".py"):
                full = os.path.join(root, name)
                found.append(os.path.relpath(full, vault_root))
    return sorted(found)


def build_index(vault_root, out_path=None, threshold=LINE_THRESHOLD,
                max_index_bytes=MAX_INDEX_BYTES) -> dict:
    """Builds the index dict for every eligible module over the threshold.

    Unparseable files are recorded in 'skipped' (they are ineligible until
    they parse again; Phase 1 already gates syntax). With out_path the
    index is written (size-policed, Rule #72 class); without it the dict is
    returned for inspection only.
    """
    files = {}
    skipped = []
    for rel in _discover_code(vault_root):
        full = os.path.join(vault_root, rel)
        with open(full, "r", encoding="utf-8") as fh:
            text = fh.read()
        lines = text.splitlines()
        if len(lines) <= threshold:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            skipped.append(rel)
            continue
        files[rel] = {
            "lines": len(lines),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "syms": _extract_symbols(tree),
        }
    index = {
        "version": 1,
        "built_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "line_threshold": threshold,
        "files": files,
        "skipped": skipped,
    }
    # compact separators: the index is an agent-read surface, not a
    # human-edited config — keep the bounded channel small.
    serialized = json.dumps(index, ensure_ascii=False,
                            separators=(",", ":"))
    # Rule #72 class: the channel is bounded before ANY materialization,
    # with or without a write target.
    if len(serialized.encode("utf-8")) > max_index_bytes:
        raise ValueError(
            f"code line index exceeds the size police "
            f"({len(serialized)} > {max_index_bytes} bytes); refusing an "
            f"unbounded data channel (Rule #72 class)")
    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(serialized)
    return index


def verify_freshness(vault_root, index_path=None) -> tuple:
    """Returns (ok, message): True only when the index matches the sources.

    RED on: missing index, an indexed module no longer eligible, any sha256
    drift, or a newly-eligible module not in the index.
    """
    index_path = index_path or os.path.join(vault_root, INDEX_REL)
    if not os.path.exists(index_path):
        return False, (f"missing index {os.path.basename(index_path)} "
                       f"(run code_line_index.py build)")
    try:
        with open(index_path, "r", encoding="utf-8") as fh:
            index = json.load(fh)
    except (OSError, ValueError) as err:
        return False, f"index unreadable: {err}"
    files = index.get("files", {})
    threshold = int(index.get("line_threshold", LINE_THRESHOLD))
    stale = []
    current = {}
    for rel in _discover_code(vault_root):
        full = os.path.join(vault_root, rel)
        try:
            with open(full, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as err:
            stale.append(f"{rel}: unreadable ({err})")
            continue
        if len(text.splitlines()) <= threshold:
            continue
        try:
            ast.parse(text)
        except SyntaxError:
            continue
        current[rel] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    for rel, meta in files.items():
        if rel not in current:
            stale.append(f"{rel}: indexed but no longer eligible")
        elif current[rel] != meta.get("sha256"):
            stale.append(f"{rel}: content drift (sha256 changed)")
    for rel in current:
        if rel not in files:
            stale.append(f"{rel}: newly over the {threshold}-line "
                         f"threshold, not indexed")
    if stale:
        return False, "stale code line index: " + "; ".join(stale[:8])
    return True, f"code line index fresh ({len(files)} modules)"


def show_map(rel, vault_root, index_path=None) -> int:
    """Prints the symbol map for one module (the agent read surface).

    Parses on purpose (not from the index): the map is always live, the
    index only gates freshness.
    """
    full = os.path.join(vault_root, rel)
    if not os.path.isfile(full):
        print(json.dumps({"status": "error",
                          "error": f"no such file: {rel}"}))
        return 1
    with open(full, "r", encoding="utf-8") as fh:
        text = fh.read()
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except SyntaxError as err:
        print(json.dumps({"status": "error",
                          "error": f"syntax error: {err}"}))
        return 1
    syms = _extract_symbols(tree)
    print(f"{rel} — {len(lines)} lines, {len(syms)} top-level symbols")
    for sym in syms:
        doc = f"  # {sym['d']}" if sym["d"] else ""
        if sym["k"] == "c":
            print(f"  L{sym['l']:>4}  class {sym['n']} (-> {sym['e']}){doc}")
            for name, line in sym["m"]:
                print(f"         L{line:>4}  {name}")
        else:
            print(f"  L{sym['l']:>4}  {sym['n']}() (-> {sym['e']}){doc}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="SSoT code symbol index (T10 extension): build/verify/"
                    "show the line-number surface for and_os modules >300 "
                    "lines")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("build", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--vault", default=VAULT_ROOT_DEFAULT,
                       help="Vault root (default: the enclosing vault)")
        p.add_argument("--index", default=None,
                       help="Override the index path "
                            "(default and_os/etc/code_line_index.json)")
    p_show = sub.add_parser("show", help="print the symbol map for one module")
    p_show.add_argument("path",
                        help="Vault-relative module path, e.g. "
                             "and_os/sbin/and_supervisor.py")
    p_show.add_argument("--vault", default=VAULT_ROOT_DEFAULT)
    args = parser.parse_args()
    cmd = args.cmd
    if cmd == "build":
        index_path = args.index or os.path.join(args.vault, INDEX_REL)
        try:
            index = build_index(args.vault, out_path=index_path)
        except ValueError as err:
            print(json.dumps({"status": "error", "error": str(err)}))
            return 1
        print(json.dumps({
            "status": "ok", "command": "build",
            "modules": len(index["files"]),
            "skipped": len(index["skipped"]),
            "index": os.path.relpath(index_path, args.vault),
        }))
        return 0
    if cmd == "verify":
        ok, msg = verify_freshness(args.vault, index_path=args.index)
        print(json.dumps({"status": "ok" if ok else "stale", "message": msg}))
        return 0 if ok else 1
    return show_map(args.path, args.vault)


if __name__ == "__main__":
    sys.exit(main())
