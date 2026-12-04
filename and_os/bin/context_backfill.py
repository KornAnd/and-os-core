#!/usr/bin/env python3
"""
context_backfill.py — One-shot reconciliation of the CONTEXT.md
materialized views (R4, 30.11 link-autosystem fix).

The projector reacts to live events only (create/modify/delete). Notes
created before the projector existed, or while the daemon was down, were
never projected and remain orphan islands in the graph; auto-link lines
for trashed/moved notes (the pre-R4 add-only daemon) remain dead in the
maps. This tool is the reconciliation pass:

  --dry-run   (default) list true orphans with their resolved owner map
  --apply     project every true orphan into its owner CONTEXT.md
  --clean     remove dead auto-marked lines from every CONTEXT.md map
              (a target is live if it resolves vault-relative,
              folder-relative, or as a unique short name)
  --rescan    report the true-orphan count; exit 1 when any orphan
              remains outside the volatile zones (the step gate)

True orphan = a .md note with zero resolved INBOUND wikilinks (the
Obsidian "unlinked" definition). Inbound-only, deliberately: a note whose
only links are outbound (even to live hubs) still renders as an island in
the user's graph and lacks the zone-map entry — the projector links every
in-scope file regardless of outbound degree, so the reconciliation pass
must enforce the same invariant. CONTEXT.md maps are excluded — a zone
map is linked to its owner manually, not by the projector. Volatile
zones are out of scope by design (R3-AUTO-1); PROJECTABLE_ZONES
(audits / scratch) stay in scope. The dev_snapshots opt-in was revoked
by the 02.12 full audit F-D (growable+purge machine zone; the r4 test
pins the revocation) — stale docstring re-pinned 03.12 (W-CLOSEOUT-0312:
the pre-F-D vfs_daemon resident held the old table in memory and kept
re-projecting dev_snapshots links until the daemon restart).

The tool itself writes no state: all mutations are the projector's own
CONTEXT.md writes (owner-locked, deduplicated, timestamped).
"""

import argparse
import os
import re
import sys

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
sys.path.insert(0, VAULT_ROOT)
sys.path.insert(0, os.path.join(VAULT_ROOT, "and_os", "lib"))

from vfs.vfs_engine import VOLATILE_ZONES, PROJECTABLE_ZONES  # noqa: E402
from vfs.context_projector import ContextProjector  # noqa: E402

# Mirrors the daemon's walk filter (vfs_engine.IGNORE_DIRS plus the
# audit-script exclusions). Keep in sync on changes.
_WALK_IGNORE_DIRS = {
    ".space", ".obsidian", ".trash", "Trash", ".opencode", ".makemd",
    ".smart-env", ".git", "node_modules", ".venv", ".archive",
    ".archive_versions", "vault_shadow", "backups", "__pycache__",
    ".pytest_cache",
}
_LINK_RE = re.compile(r"\[\[([^\|\]]+)(?:\|[^\]]+)?\]\]")


def _is_volatile(rel_path: str) -> bool:
    """Volatile unless an explicit PROJECTABLE_ZONE opts back in."""
    return (any(rel_path.startswith(z) for z in VOLATILE_ZONES)
            and not any(rel_path.startswith(z) for z in PROJECTABLE_ZONES))


def _walk_notes(vault_abs: str):
    """Yield (stem, abs) for every in-scope .md file (volatile excluded).

    The stem is the vault-relative path WITHOUT the .md extension — the
    same namespace wikilink targets live in (a target is stored without
    the extension), so inbound matching is an exact key comparison.
    """
    for root, dirs, files in os.walk(vault_abs):
        dirs[:] = [d for d in dirs if d not in _WALK_IGNORE_DIRS]
        for fn in files:
            if not fn.endswith(".md") or fn.startswith("."):
                continue
            path = os.path.join(root, fn)
            stem = os.path.relpath(path, vault_abs).replace("\\", "/")[:-3]
            if _is_volatile(stem):
                continue
            yield stem, path


def _build_graph(vault_abs: str):
    """Single pass: stem -> outbound target set, plus inbound counters.

    Inbound resolution mirrors Obsidian's three link modes (the same
    rule the cleanup pass uses): a target counts as an edge into a note
    when it resolves vault-relative, folder-relative to the source map's
    directory ("shortest path when possible"), or as a unique short
    name. Anything else (0 or >1 candidates, dead path) is no edge.
    """
    nodes = {}
    paths = {}
    for stem, path in _walk_notes(vault_abs):
        paths[stem] = path
        try:
            with open(path, encoding="utf-8", errors="ignore") as handle:
                text = handle.read()
        except OSError:
            text = ""
        targets = set()
        for t in _LINK_RE.findall(text):
            t = t.strip()
            if t.endswith(".md"):
                t = t[:-3]
            targets.add(t)
        nodes[stem] = targets

    base_index = {}
    for stem in nodes:
        base_index.setdefault(os.path.basename(stem), []).append(stem)

    inbound = {stem: 0 for stem in nodes}
    for stem, targets in nodes.items():
        src_dir = os.path.dirname(paths[stem])
        for t in targets:
            if t in nodes:
                resolved = t  # 1) vault-relative
            else:
                resolved = None
                cand = os.path.join(src_dir, t)
                if os.path.isfile(cand) or os.path.isfile(cand + ".md"):
                    cand_stem = os.path.relpath(cand, vault_abs)
                    cand_stem = cand_stem.replace("\\", "/")
                    if cand_stem.endswith(".md"):
                        cand_stem = cand_stem[:-3]
                    if cand_stem in nodes:  # 2) folder-relative
                        resolved = cand_stem
                elif "/" not in t and len(base_index.get(t, ())) == 1:
                    resolved = base_index[t][0]  # 3) unique short name
            if resolved is not None:
                inbound[resolved] += 1
    return nodes, inbound


def _true_orphans(nodes, inbound):
    """Zero resolved inbound = orphan (outbound degree is irrelevant:
    a link OUT to a hub does not give the note a local zone-map entry)."""
    return sorted(
        stem for stem in nodes
        if os.path.basename(stem) != "CONTEXT"  # stems carry no .md
        and inbound[stem] == 0
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="CONTEXT.md materialized-view reconciliation (R4)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="project every true orphan into its owner map")
    mode.add_argument("--clean", action="store_true",
                      help="remove dead auto-marked lines from every map")
    mode.add_argument("--rescan", action="store_true",
                      help="report the orphan count; exit 1 when nonzero")
    args = parser.parse_args()

    projector = ContextProjector(vault_root=VAULT_ROOT)
    nodes, inbound = _build_graph(VAULT_ROOT)
    orphans = _true_orphans(nodes, inbound)

    if args.rescan:
        print("true orphans (non-volatile): %d" % len(orphans))
        for rel in orphans:
            print("  ", rel)
        return 1 if orphans else 0

    if args.clean:
        cleaned = 0
        for stem, path in _walk_notes(VAULT_ROOT):
            if os.path.basename(stem) != "CONTEXT":
                continue
            removed = projector.cleanup_dead_auto_lines(path)
            if removed:
                cleaned += removed
                print("  cleaned %d dead auto-line(s): %s" % (removed, stem))
        print("clean: %d dead auto-line(s) removed" % cleaned)
        return 0

    if args.apply:
        if not orphans:
            print("apply: nothing to do (no true orphans)")
            return 0
        for stem in orphans:
            path = os.path.join(VAULT_ROOT, stem + ".md")
            owner = projector.find_owner_context(path)
            changed, owner_ctx = projector.sync_file_addition(path)
            if changed and owner_ctx:
                print("  linked: %s -> %s" % (
                    stem, os.path.relpath(owner_ctx, VAULT_ROOT)))
            elif owner:
                print("  skipped (no change): %s -> %s" % (
                    stem, os.path.relpath(owner, VAULT_ROOT)))
            else:
                print("  NO OWNER for %s" % stem)
        print("apply: %d orphan(s) processed" % len(orphans))
        return 0

    # Default: dry-run report.
    print("true orphans (non-volatile): %d" % len(orphans))
    for stem in orphans:
        owner = projector.find_owner_context(os.path.join(VAULT_ROOT,
                                                          stem + ".md"))
        owner_rel = (os.path.relpath(owner, VAULT_ROOT)
                     if owner else "NONE")
        print("  %-70s -> %s" % (stem, owner_rel))
    return 0


if __name__ == "__main__":
    sys.exit(main())
