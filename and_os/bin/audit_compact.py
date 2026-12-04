#!/usr/bin/env python3
"""
audit_compact.py - Bound the audit-report zone (Rule #76, 24.11 R16, T3.1).

The zone and_os/var/audits/ holds dev-flow engineering reports and audit
reports (var_retention channel: audit_reports, previously declared
"immutable history, no auto-trim" = unbounded). The Rule #76 growth gate
caps the zone at 20 files (27.11, the operator directive: reports cap 15-20);
this compactor keeps the newest KEEP_N (default 25, the crons pass
--keep 15) and relocates the older files to the home archive
~/.and_os/archive/audits/ (outside the Vault and the 5GB backup quota -
same relocation pattern as telemetry_compact). Content is preserved:
move, never delete (Rule #53).

27.11 (the operator directive): the compactor is the shared zone-bounding
engine for BOTH report zones — and_os/var/audits/ and Nero/reports/
(cron reports_compact, zone+archive+keep+exclude parameterized;
--exclude protects zone infrastructure files such as the reports zone's
_TEMPLATE.md from relocation).

25.11 deep audit (s6, F-D4): the selector covers ALL zone files (the
original .md-only scope left the non-md forensic artifacts resident,
pinning the zone at the cap). See select_for_relocation / INDEX_FILES.

Idempotent: below the threshold it is a no-op. --dry-run reports what
would happen without touching anything.
"""

import os
import re
import shutil
import sys
import time

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

import argparse
import json

VAULT_ROOT = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", ".."))
DEFAULT_ZONE = os.path.join(VAULT_ROOT, "and_os", "var", "audits")
DEFAULT_ARCHIVE = os.path.join(
    os.path.expanduser("~"), ".and_os", "archive", "audits")
DEFAULT_KEEP_N = 25

# 26.11 core audit (s4): the 24.11 compaction relocated 15 reports WITHOUT
# a wikilink cascade and left 16 dead links behind (Vault.md x15 +
# context_export.md x1). The cascade below rewrites those links to plain
# text with an archive pointer, so the vault-wide link gate stays green.

_WIKILINK_RE = re.compile(r"\[\[([^\]|]+?)(?:\|[^\]]+?)?\]\]")
_SCAN_SKIP_DIRS = {".venv", "node_modules", "__pycache__",
                   ".archive_versions", "vault_shadow", "tmp"}


def _cascade_wikilinks(vault_root: str, moved_rels, archive_dir: str = "",
                       predict: bool = False) -> int:
    """Rewrite wikilinks that target the just-relocated reports.

    For every moved file, replaces path-form links
    ([[and_os/var/audits/X]]) and bare-name links ([[X]]) — the latter
    only when the basename is no longer resolvable ANYWHERE else in the
    vault (a live twin note keeps its links valid). The archive directory
    is excluded from resolution AND from rewriting: after the move the
    moved file's basename resolves there, and archived content is not
    ours to edit (in production the archive sits outside the Vault, in
    tests it may be inside the fixture root). Returns the number of
    vault files updated.

    predict=True (26.11 core finish f2): simulate the POST-move state —
    the relocated files are excluded from the resolvable inventory, and
    files that would change are counted but NOT written. Used by
    --dry-run so an operator sees which links would be rewritten before
    any move happens.
    """
    skip = {os.path.abspath(archive_dir)} if archive_dir else set()
    moved_basenames = {os.path.basename(m) for m in moved_rels}

    def _prune(dirpath, dirnames):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d not in _SCAN_SKIP_DIRS
                       and os.path.abspath(os.path.join(dirpath, d)) not in skip]

    # Single basename inventory (archive excluded): a bare link dies only
    # when its target name resolves nowhere in the vault.
    resolvable = set()
    for dirpath, dirnames, filenames in os.walk(vault_root):
        _prune(dirpath, dirnames)
        if predict:
            # Simulate the post-move state: the relocated files are no
            # longer resident, so a bare link to them is already dead.
            filenames = [f for f in filenames if f not in moved_basenames]
        resolvable.update(filenames)

    specs = []  # (matching link targets, plain-text replacement)
    for moved_rel in moved_rels:
        name = os.path.basename(moved_rel)
        stem = name[:-3] if name.endswith(".md") else name
        rel_nostem = moved_rel[:-3] if moved_rel.endswith(".md") else moved_rel
        targets = {rel_nostem, moved_rel}
        if stem not in resolvable and f"{stem}.md" not in resolvable:
            targets.add(stem)
        specs.append(
            (targets, f"{name} (compacted to ~/.and_os/archive/audits/, Rule #76)"))

    def _rewrite(match):
        target = match.group(1).strip()
        for targets, repl in specs:
            if target in targets:
                return repl
        return match.group(0)

    updated = 0
    for dirpath, dirnames, filenames in os.walk(vault_root):
        _prune(dirpath, dirnames)
        for fn in filenames:
            if not fn.endswith(".md"):
                continue
            path = os.path.join(dirpath, fn)
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except (OSError, ValueError):
                continue
            new_text = _WIKILINK_RE.sub(_rewrite, text)
            if new_text != text:
                if not predict:
                    tmp = path + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as fh:
                        fh.write(new_text)
                    os.replace(tmp, path)
                updated += 1
    return updated


# The zone index is the SSoT of the zone (audits.md) — it is never a
# relocation candidate. 25.11 hardening (D): the 24.11 .md-only selector
# left the non-md forensic artifacts permanently resident, pinning the
# zone at exactly the Rule #76 cap (25 md + 5 artifacts = 30) so every
# new report re-overflowed the gate. The selector now keeps the newest
# keep_n of ALL zone files except the index.
INDEX_FILES = ("audits.md",)


def select_for_relocation(zone: str, keep_n: int, excludes=()) -> tuple[list[str], list[str]]:
    """Return (keep, relocate) file lists sorted by mtime, newest first.

    excludes (27.11, the operator directive: reports cap 15-20): zone
    infrastructure files (e.g. Nero/reports/_TEMPLATE.md) that are never
    relocation candidates and do not consume the keep budget (same class
    as INDEX_FILES). CONTEXT.md (the zone map) is protected built-in for
    every zone (27.11 live incident: the reports compaction almost lost
    the zone's registry files).
    """
    excludes = set(excludes) | {"CONTEXT.md"}
    files = []
    for name in os.listdir(zone):
        path = os.path.join(zone, name)
        if name in INDEX_FILES or name in excludes:
            continue
        if os.path.isfile(path):
            files.append((os.path.getmtime(path), path))
    files.sort(reverse=True)
    keep = [p for _, p in files[:keep_n]]
    relocate = [p for _, p in files[keep_n:]]
    return keep, relocate


def compact(zone: str, archive_dir: str, keep_n: int, dry_run: bool,
            vault_root: str = None, excludes=()) -> dict:
    if vault_root is None:
        vault_root = os.path.abspath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", ".."))
    keep, relocate = select_for_relocation(zone, keep_n, excludes=excludes)
    moved = []
    if not dry_run:
        os.makedirs(archive_dir, exist_ok=True)
        for path in relocate:
            dest = os.path.join(archive_dir, os.path.basename(path))
            shutil.move(path, dest)  # cross-device safe (copy + remove)
            moved.append(os.path.relpath(path, vault_root))
        # 26.11 core audit (s4): the relocation cascade — a moved report
        # must not leave dead wikilinks behind (the 24.11 compaction did).
        cascaded = _cascade_wikilinks(vault_root, moved, archive_dir)
    else:
        # 26.11 core finish (f2): the dry run PREDICTS the cascade
        # (the previous hardcoded 0 lied — an operator could not see
        # which links would be rewritten before the move).
        reloc_rels = [os.path.relpath(p, vault_root) for p in relocate]
        cascaded = _cascade_wikilinks(vault_root, reloc_rels, archive_dir,
                                      predict=True)
    return {
        "zone": zone,
        "keep_n": keep_n,
        "kept": len(keep),
        "relocated": len(relocate),
        "relocated_files": [os.path.basename(p) for p in relocate],
        "dry_run": dry_run,
        "archive_dir": archive_dir,
        "cascaded_files": cascaded,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Bound the audit-report zone (Rule #76 compactor)")
    parser.add_argument("--zone", default=DEFAULT_ZONE)
    parser.add_argument("--archive-dir", default=DEFAULT_ARCHIVE)
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP_N)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--exclude", action="append", default=[],
        help="zone infrastructure file(s) never relocated (repeatable; "
             "e.g. the reports zone's _TEMPLATE.md)")
    args = parser.parse_args(argv)

    result = compact(args.zone, args.archive_dir, args.keep, args.dry_run,
                     excludes=args.exclude)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
