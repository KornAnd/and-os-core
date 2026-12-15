#!/usr/bin/env python3
"""
context_projector.py — Materialized View Projector for Canonical CONTEXT.md files.
Part of AnD os VFS Subsystem (and_os/lib/vfs/).

Role:
  - Takes file-system events (create/modify/delete) from the VFS Engine.
  - Resolves the nearest 3-Tier Canonical CONTEXT.md owner.
  - Safely updates links and timestamps without breaking existing markdown layouts.
"""

import fcntl
import hashlib
import os
import re
import sys
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))

# Shape of an auto-link line written by this projector, covering both the
# current EN marker and the legacy RU marker. Used by the F5(g) self-heal:
# entries whose target no longer resolves to a file are repaired in place
# instead of being left as dead routing.
_AUTO_LINK_RE = re.compile(
    r"^(\s*-\s*)\[\[([^\]|]+)(?:\|([^\]]+))?\]\]"
    r"\s*\u2014\s*(?:\u0434\u043e\u0431\u0430\u0432\u043b\u0435\u043d \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0438|added automatically)\s*$"
)

try:
    from .vfs_engine import VOLATILE_ZONES, PROJECTABLE_ZONES
except ImportError:  # Standalone execution of the debug stub below
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from vfs.vfs_engine import VOLATILE_ZONES, PROJECTABLE_ZONES


# Directory names excluded from the basename-uniqueness scan. Mirrors
# health_grid.graph_probe.IGNORE_DIRS (keep in sync on changes).
_INDEX_IGNORE_DIRS = {
    ".space", ".obsidian", ".trash", "Trash", ".opencode", ".makemd",
    ".smart-env", ".git", "node_modules", ".venv", ".archive",
    ".archive_versions", ".vault_shadow", "vault_shadow", "backups",
    "scratch", "tmp", "var",
}


class ContextProjector:
    def __init__(self, vault_root: str = VAULT_ROOT):
        self.vault_root = vault_root

    @staticmethod
    def _basename_unique_and_self(vault_abs: str, base_name: str, rel_vault: str) -> bool:
        """True iff exactly one visible .md file in the vault carries
        base_name (stem) and that file is rel_vault itself.

        A short-name wikilink [[base_name]] resolves to a note only while
        the basename is unambiguous (graph semantics: 0 or >1 candidate
        = broken link, no edge). Counting a colliding short-name reference
        as 'already linked' silently suppressed registration of legitimate
        files (33x GUIDELINES.md, 7x README.md — audit 11-16/11-17,
        finding P1-3: added=0 / already_linked=77).
        """
        target = unicodedata.normalize("NFC", base_name)
        wanted = unicodedata.normalize("NFC", rel_vault)
        found = []
        for root, dirs, files in os.walk(vault_abs):
            dirs[:] = [d for d in dirs if d not in _INDEX_IGNORE_DIRS]
            for fn in files:
                if fn.lower().endswith(".md") and os.path.splitext(fn)[0] == target:
                    found.append(unicodedata.normalize(
                        "NFC", os.path.relpath(os.path.join(root, fn), vault_abs)))
                    if len(found) > 1:
                        return False
        return len(found) == 1 and found[0] in (wanted, wanted + ".md")

    def find_owner_context(self, abs_or_rel_path: str) -> Optional[str]:
        """Traverse upwards to find the nearest canonical CONTEXT.md."""
        abs_path = os.path.abspath(abs_or_rel_path) if os.path.isabs(abs_or_rel_path) else os.path.join(self.vault_root, abs_or_rel_path)
        
        # Start from the file's parent directory
        curr = os.path.dirname(abs_path) if os.path.isfile(abs_path) else abs_path
        
        while True:
            candidate = os.path.join(curr, "CONTEXT.md")
            if os.path.isfile(candidate):
                return candidate
            if curr == self.vault_root or len(curr) <= len(self.vault_root):
                break
            parent = os.path.dirname(curr)
            if parent == curr:
                break
            curr = parent
            
        root_context = os.path.join(self.vault_root, "CONTEXT.md")
        return root_context if os.path.isfile(root_context) else None

    def ensure_zone_context(self, abs_zone_dir: str) -> Tuple[bool, Optional[str]]:
        """Create a minimal canonical CONTEXT.md for a knowledge-zone dir.

        A knowledge zone is a direct child of an island (scope B, user GO
        13.14): the new map carries an up-link to the nearest ancestor
        CONTEXT (the island map, chaining up toward the vault root) and a
        '## Files' section where the projector's auto-links accumulate.

        Idempotent: an existing CONTEXT.md is never touched — returns
        (False, path). Fail-closed: when no ancestor CONTEXT.md exists the
        new map would be unlinkable (Rule #76 link gate), so nothing is
        created and the refusal is loud on stderr.
        """
        abs_dir = os.path.abspath(abs_zone_dir)
        if not os.path.isdir(abs_dir):
            return False, None
        vault_abs = os.path.abspath(self.vault_root)
        if not abs_dir.startswith(vault_abs + os.sep):
            sys.stderr.write(
                "[context_projector] Refusing zone creation outside the "
                f"vault root: {abs_dir}\n")
            return False, None

        ctx_path = os.path.join(abs_dir, "CONTEXT.md")
        if os.path.isfile(ctx_path):
            return False, ctx_path  # already a zone; never touch it

        parent_ctx = self.find_owner_context(abs_dir)
        if parent_ctx is None:
            sys.stderr.write(
                "[context_projector] Zone %s has no ancestor CONTEXT.md; "
                "refusing to create an unlinkable map (Rule #76)\n" % abs_dir)
            return False, None

        parent_rel = os.path.relpath(parent_ctx, vault_abs)
        if parent_rel.lower().endswith(".md"):
            parent_rel = parent_rel[:-3]
        parent_label = os.path.basename(os.path.dirname(parent_ctx))
        zone_name = os.path.basename(abs_dir)
        today = datetime.now().date().isoformat()

        content = (
            "---\n"
            f"created: {today}\n"
            f"updated: {today}\n"
            "type: context\n"
            "tags:\n"
            "  - context\n"
            "status: approved\n"
            "---\n"
            "\n"
            f"# {zone_name}/ \u2014 Context Map\n"
            "\n"
            "Auto-created by vfs_sentinel (zone projector, user GO 13.14).\n"
            "Files created inside this knowledge zone are linked here\n"
            "automatically; navigation chains up through the up-link below.\n"
            "\n"
            f"- [[{parent_rel}|\u2190 Up to {parent_label}/]]\n"
            "\n"
            "## Files\n"
            "\n"
            "*No entries yet \u2014 files created in this zone appear here "
            "automatically.*\n"
        )

        try:
            # O_EXCL: atomic create; a racing writer (the single daemon is
            # the only zone writer, but be strict) wins and we defer to it.
            fd = os.open(ctx_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False, ctx_path
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        return True, ctx_path

    @contextmanager
    def _owner_lock(self, context_path: str):
        """Serialize read-modify-write cycles per owner CONTEXT.md (C13 F8).

        Two concurrent vault sessions both read the owner and then appended
        their auto-link, producing duplicated entries (observed in
        Nero/cg_core/CONTEXT.md). An exclusive flock on a per-owner lock
        file — kept in and_os/var/locks, outside the knowledge islands —
        closes that race.
        """
        # S6 sha1 — documented rationale (03.12 W-FIX3 F-SEC-2): a stable
        # per-path name for the flock file (16 hex chars), non-
        # cryptographic; switching the digest would rename existing lock
        # files and orphan them in the locks zone.
        digest = hashlib.sha1(os.path.abspath(context_path).encode("utf-8")).hexdigest()[:16]
        lock_dir = os.path.join(self.vault_root, "and_os", "var", "locks")
        os.makedirs(lock_dir, exist_ok=True)
        lock_path = os.path.join(lock_dir, f"context_{digest}.lock")
        with open(lock_path, "w") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def sync_file_addition(self, abs_file_path: str) -> Tuple[bool, Optional[str]]:
        """Add link to owner CONTEXT.md if not already present."""
        filename = os.path.basename(abs_file_path)
        if filename == "CONTEXT.md" or filename.startswith("."):
            return False, None

        abs_file = os.path.abspath(abs_file_path)
        vault_abs = os.path.abspath(self.vault_root)

        # Invariant (R3 F5g): only files inside the vault root may be
        # projected. A foreign path would otherwise yield a "../.." target
        # and corrupt the owner map.
        if not abs_file.startswith(vault_abs + os.sep):
            sys.stderr.write(
                f"[context_projector] Refusing projection: {abs_file} is outside the vault root {vault_abs}\n"
            )
            return False, None

        # Volatile system zones (checkpoints, shadows, runtime state): their .md
        # files are CoW copies, not live content — never project links from them.
        # Stable subzones (PROJECTABLE_ZONES, e.g. the durable audits reports)
        # opt back into projection despite the volatile parent (30.11 fix:
        # unprojected var/audits reports were permanent graph islands).
        rel_path = os.path.relpath(abs_file, vault_abs).replace("\\", "/")
        if any(rel_path.startswith(zone) for zone in VOLATILE_ZONES) \
                and not any(rel_path.startswith(zone) for zone in PROJECTABLE_ZONES):
            return False, None

        owner_context = self.find_owner_context(abs_file)
        if not owner_context or not os.path.exists(owner_context):
            return False, None

        base_name = filename[:-3] if filename.endswith(".md") else filename
        rel_to_vault = rel_path[:-3] if rel_path.endswith(".md") else rel_path

        # Defense in depth: a valid target is always a clean vault-relative
        # path. Anything else indicates a broken root configuration.
        if rel_to_vault.startswith("..") or rel_to_vault.startswith("/") \
                or rel_to_vault != os.path.normpath(rel_to_vault):
            sys.stderr.write(
                f"[context_projector] Refusing projection: non-canonical target '{rel_to_vault}' for {abs_file}\n"
            )
            return False, None

        with self._owner_lock(owner_context):
            with open(owner_context, "r", encoding="utf-8") as f:
                content = f.read()
            lines = content.splitlines()

            # Links count as "already linked" only while they actually
            # resolve to THIS file (R3 F5g + audit 11-17, finding P1-3):
            # a path target must be canonical and equal rel_to_vault; a
            # short-name target must resolve unambiguously to this file
            # (a colliding basename is a broken link, not a link — foreign
            # files sharing the stem no longer suppress registration, and
            # the self-heal below stays reachable).
            path_targets = set()
            short_names = set()
            for raw in re.findall(r"\[\[([^\|\]]+)(?:\|[^\]]+)?\]\]", content):
                target = raw.strip()
                if target.endswith(".md"):
                    target = target[:-3]
                if "/" in target:
                    t_abs = os.path.join(vault_abs, target)
                    if not (os.path.isfile(t_abs) or os.path.isfile(t_abs + ".md")):
                        continue
                    path_targets.add(target)
                else:
                    short_names.add(target)

            already_linked = rel_to_vault in path_targets
            if not already_linked and base_name in short_names:
                already_linked = self._basename_unique_and_self(
                    vault_abs, base_name, rel_to_vault)

            # Self-heal (R3 F5g): legacy auto-link entries for this file whose
            # target does not resolve (corrupted home-relative prefix) are
            # rewritten to the canonical target, or removed when a correct
            # entry already exists. Foreign short-name entries (no "/") and
            # resolvable targets are never touched.
            healed_canonical = 0
            repaired = 0
            for i in range(len(lines) - 1, -1, -1):
                match = _AUTO_LINK_RE.match(lines[i])
                if not match:
                    continue
                target = match.group(2)
                if target == rel_to_vault or "/" not in target:
                    continue
                if os.path.basename(target) != base_name:
                    continue
                entry_abs = os.path.join(vault_abs, target)
                if os.path.isfile(entry_abs) or os.path.isfile(entry_abs + ".md"):
                    continue
                alias = match.group(3) or filename
                if already_linked or healed_canonical:
                    del lines[i]
                else:
                    lines[i] = f"{match.group(1)}[[{rel_to_vault}|{alias}]] — added automatically"
                    healed_canonical += 1
                repaired += 1

            if repaired:
                self._write_context_lines(owner_context, lines)
                return True, owner_context

            if already_linked:
                return False, owner_context  # Already linked

            # Inject link into owner CONTEXT.md
            new_entry = f"- [[{rel_to_vault}|{filename}]] — added automatically"
            insert_idx = -1
            for i, line in enumerate(lines):
                if re.search(r"^##\s*(?:Файлы|Карта|Структура|Содержимое|Документы|Files)", line, re.IGNORECASE):
                    insert_idx = i + 1
                    break

            if insert_idx != -1:
                lines.insert(insert_idx, new_entry)
            else:
                lines.extend(["", "## Файлы", "", new_entry])

            self._write_context_lines(owner_context, lines)
            return True, owner_context

    def sync_file_removal(self, abs_file_path: str) -> Tuple[bool, Optional[str]]:
        """Remove the file's auto-link line(s) from its owner CONTEXT.md.

        The removal half of the materialized view (30.11 fix). Before R4
        the projector was add-only: the daemon's deletion branch marked
        the index row but never unprojected the note, so every
        trashed/moved note left its map line behind (the W49 incident
        class), and the per-file self-heal in sync_file_addition was
        unreachable for a file that no longer exists.

        Only auto-marked lines are removed (the EN marker and the legacy
        RU marker); human-written entries with the same target stay
        (R3 F5g invariant). Both target forms are matched: the canonical
        vault-relative path and the folder-relative "shortest path" form
        resolved against the owner map's directory.
        """
        filename = os.path.basename(abs_file_path)
        if filename == "CONTEXT.md" or filename.startswith("."):
            return False, None

        abs_file = os.path.abspath(abs_file_path)
        vault_abs = os.path.abspath(self.vault_root)
        if not abs_file.startswith(vault_abs + os.sep):
            return False, None

        rel_path = os.path.relpath(abs_file, vault_abs).replace("\\", "/")
        # A removed file in a volatile zone never had a map line.
        if any(rel_path.startswith(zone) for zone in VOLATILE_ZONES) \
                and not any(rel_path.startswith(zone) for zone in PROJECTABLE_ZONES):
            return False, None

        owner_context = self.find_owner_context(os.path.dirname(abs_file))
        if not owner_context or not os.path.exists(owner_context):
            return False, None

        rel_to_vault = rel_path[:-3] if rel_path.endswith(".md") else rel_path
        owner_dir = os.path.dirname(os.path.abspath(owner_context))
        try:
            rel_to_owner = os.path.relpath(abs_file, owner_dir).replace("\\", "/")
        except ValueError:  # different drives (impossible on the live vault)
            rel_to_owner = rel_to_vault
        rel_to_owner = rel_to_owner[:-3] if rel_to_owner.endswith(".md") else rel_to_owner

        wanted = {rel_to_vault, rel_to_vault + ".md", rel_to_owner,
                  rel_to_owner + ".md"}
        with self._owner_lock(owner_context):
            with open(owner_context, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            changed = False
            for i in range(len(lines) - 1, -1, -1):
                match = _AUTO_LINK_RE.match(lines[i])
                if not match:
                    continue
                if match.group(2).strip() in wanted:
                    del lines[i]
                    changed = True
            if changed:
                self._write_context_lines(owner_context, lines)
        return changed, owner_context

    def cleanup_dead_auto_lines(self, context_path: str) -> int:
        """Remove auto-marked lines whose target resolves nowhere.

        A target is LIVE if it resolves by ANY of Obsidian's three
        resolution modes: vault-relative, folder-relative to this map's
        directory, or as a unique short name. Only auto-marked entries
        die; human lines are never touched (R3 F5g). Returns the number
        of lines removed.
        """
        context_abs = os.path.abspath(context_path)
        vault_abs = os.path.abspath(self.vault_root)
        if not context_abs.startswith(vault_abs + os.sep):
            return 0
        map_dir = os.path.dirname(context_abs)
        with self._owner_lock(context_abs):
            with open(context_abs, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            removed = 0
            for i in range(len(lines) - 1, -1, -1):
                match = _AUTO_LINK_RE.match(lines[i])
                if not match:
                    continue
                if self._target_resolves(vault_abs, map_dir, match.group(2)):
                    continue
                del lines[i]
                removed += 1
            if removed:
                self._write_context_lines(context_abs, lines)
        return removed

    def _target_resolves(self, vault_abs: str, map_dir: str, target: str) -> bool:
        """Obsidian's three resolution modes for a wikilink target."""
        target = target.strip()
        t = target[:-3] if target.endswith(".md") else target
        # 1) vault-relative
        if os.path.isfile(os.path.join(vault_abs, t)) \
                or os.path.isfile(os.path.join(vault_abs, t + ".md")):
            return True
        # 2) folder-relative to the map's directory
        if os.path.isfile(os.path.join(map_dir, t)) \
                or os.path.isfile(os.path.join(map_dir, t + ".md")):
            return True
        # 3) unique short name
        if "/" not in t:
            return self._short_name_resolves(vault_abs, t)
        return False

    @staticmethod
    def _short_name_resolves(vault_abs: str, base_name: str) -> bool:
        """True iff exactly one visible .md file carries the basename
        (graph semantics: 0 or >1 candidate = broken link, no edge)."""
        target = unicodedata.normalize("NFC", base_name)
        found = 0
        for root, dirs, files in os.walk(vault_abs):
            dirs[:] = [d for d in dirs if d not in _INDEX_IGNORE_DIRS]
            for fn in files:
                if fn.lower().endswith(".md") \
                        and unicodedata.normalize("NFC", os.path.splitext(fn)[0]) == target:
                    found += 1
                    if found > 1:
                        return False
        return found == 1

    def _append_lines_to_map(self, context_path: str, lines: List[str]) -> None:
        """Insert auto-link lines after the map's Files-section header.

        Used by backfill_zones to deposit the moved lines. Deduplicates
        against the map's existing auto entries (C13 F8) and drops the
        creation placeholder once real entries exist; the projection
        timestamp is refreshed via _write_context_lines.
        """
        targets = []
        for ln in lines:
            m = _AUTO_LINK_RE.match(ln)
            if m:
                targets.append(m.group(2))
        if not targets:
            return
        with self._owner_lock(context_path):
            with open(context_path, "r", encoding="utf-8") as f:
                cur = f.read().splitlines()
            existing = set()
            for ln in cur:
                m = _AUTO_LINK_RE.match(ln)
                if m:
                    existing.add(m.group(2))
            new = [ln for ln, t in zip(lines, targets) if t not in existing]
            if not new:
                return
            insert_idx = -1
            for i, ln in enumerate(cur):
                if re.search(r"^##\s*(?:Файлы|Карта|Структура|Содержимое|Документы|Files)",
                             ln, re.IGNORECASE):
                    insert_idx = i + 1
                    break
            cur = [ln for ln in cur if not ln.startswith("*No entries yet")]
            if insert_idx != -1:
                # The placeholder removal may shift the header index down.
                insert_idx = -1
                for i, ln in enumerate(cur):
                    if re.search(r"^##\s*(?:Файлы|Карта|Структура|Содержимое|Документы|Files)",
                                 ln, re.IGNORECASE):
                        insert_idx = i + 1
                        break
            if insert_idx != -1:
                cur[insert_idx:insert_idx] = new
            else:
                cur.extend(["", "## Файлы", ""] + new)
            self._write_context_lines(context_path, cur)

    def backfill_zones(self, zone_dirs: List[str],
                       dry_run: bool = False) -> Dict[str, Any]:
        """Create maps for EXISTING zones and re-own their auto-links.

        Scope (user GO 13.14): applies the zone feature to the zones that
        existed before it (the baseline dirs). For each zone dir without
        a CONTEXT.md:

        1. create the minimal map (ensure_zone_context: up-link + Files);
        2. MOVE the auto-marked link lines pointing inside the zone from
           the old owner map (the island CONTEXT) into the new map.

        Why move and not just create: a file's owner is its nearest
        CONTEXT.md. Leaving the auto-lines in the island map while the
        zone owns the file would break sync_file_removal — on deletion it
        resolves the NEW owner (the zone map), finds no line there, and
        the stale line in the island map stays forever (W49 class).
        Moving keeps the materialized view coherent: auto-lines live
        exactly where the owner map is.

        Invariants: human lines are never touched (R3 F5g); dead auto-
        lines pointing into the zone are removed (self-heal philosophy);
        short-form auto-lines move only when their basename is unique
        under the zone (ambiguous = left + counted); files that were never
        auto-linked stay unlisted (adoption is context_backfill's job);
        idempotent (zones with an existing map are skipped). dry_run
        reports the plan without writing (Rule #53: mass ops dry-run).
        """
        report: Dict[str, Any] = {
            "zones_created": 0, "zones_skipped": 0, "zone_files_total": 0,
            "lines_moved": 0, "dead_removed": 0, "short_ambiguous_left": 0,
            "dry_run": bool(dry_run),
        }
        vault_abs = os.path.abspath(self.vault_root)
        for zone_dir in zone_dirs:
            zone_abs = os.path.abspath(zone_dir)
            if not os.path.isdir(zone_abs):
                continue
            ctx_path = os.path.join(zone_abs, "CONTEXT.md")
            if os.path.isfile(ctx_path):
                report["zones_skipped"] += 1  # idempotent
                continue
            old_map = self.find_owner_context(zone_abs)
            if old_map is None:
                report["zones_skipped"] += 1  # ensure would refuse (Rule #76)
                continue
            report["zones_created"] += 1

            # Files under the zone (canonical + short-form match set).
            stems: Dict[str, int] = {}
            zone_file_count = 0
            for root, dirs, files in os.walk(zone_abs):
                dirs[:] = [d for d in dirs
                           if d not in _INDEX_IGNORE_DIRS
                           and not d.startswith(".")]
                for fn in files:
                    if fn.endswith(".md") or fn.endswith(".base"):
                        zone_file_count += 1
                        stem = unicodedata.normalize(
                            "NFC", os.path.splitext(fn)[0])
                        stems[stem] = stems.get(stem, 0) + 1
            report["zone_files_total"] += zone_file_count

            # Classify the old map's auto-lines for this zone.
            zone_rel = os.path.relpath(zone_abs, vault_abs).replace("\\", "/")
            try:
                with open(old_map, "r", encoding="utf-8") as f:
                    old_lines = f.read().splitlines()
            except OSError as err:
                sys.stderr.write(
                    f"[context_projector] backfill: cannot read {old_map}: "
                    f"{err}; zone {zone_rel} map created, lines left\n")
                continue
            keep = list(old_lines)
            moved: List[str] = []
            dead = 0
            ambiguous = 0
            for i in range(len(old_lines) - 1, -1, -1):
                m = _AUTO_LINK_RE.match(old_lines[i])
                if not m:
                    continue
                target = m.group(2).strip()
                t_stem = target[:-3] if target.endswith(".md") else target
                if t_stem.startswith(zone_rel + "/"):
                    if os.path.isfile(os.path.join(vault_abs, t_stem)) \
                            or os.path.isfile(
                                os.path.join(vault_abs, t_stem + ".md")):
                        moved.append(old_lines[i])
                    else:
                        dead += 1  # dead auto-line: self-heal removes it
                    del keep[i]
                elif "/" not in t_stem:
                    n_stem = unicodedata.normalize("NFC", t_stem)
                    if stems.get(n_stem) == 1:
                        moved.append(old_lines[i])
                        del keep[i]
                    else:
                        ambiguous += 1  # unique-short-name not provable here
            report["lines_moved"] += len(moved)
            report["dead_removed"] += dead
            report["short_ambiguous_left"] += ambiguous

            if dry_run:
                continue
            created, _new_map = self.ensure_zone_context(zone_abs)
            if not created:
                report["zones_created"] -= 1
                report["zones_skipped"] += 1
                continue
            if moved or dead:
                with self._owner_lock(old_map):
                    self._write_context_lines(old_map, keep)
            if moved:
                self._append_lines_to_map(ctx_path, moved)
        return report

    def _write_context_lines(self, context_path: str, lines: List[str]) -> None:
        """Persist context lines and refresh the projection timestamp."""
        # C13 F8: idempotency — drop duplicate auto-link entries (same
        # target) left behind by concurrent syncs; keep the first occurrence.
        seen_targets = set()
        deduped: List[str] = []
        for line in lines:
            match = _AUTO_LINK_RE.match(line)
            if match:
                if match.group(2) in seen_targets:
                    continue
                seen_targets.add(match.group(2))
            deduped.append(line)
        lines = deduped

        today_str = datetime.now().strftime("%d.%m.%Y")
        updated_ts = False
        for i in range(len(lines) - 1, -1, -1):
            if "Обновлено:" in lines[i] or "Updated:" in lines[i]:
                lines[i] = f"*Обновлено: {today_str}*"
                updated_ts = True
                break
        if not updated_ts:
            lines.append(f"\n*Обновлено: {today_str}*")

        with open(context_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    projector = ContextProjector()
    owner = projector.find_owner_context("Nero/profile/health/my/TEST.md")
    print("Owner for health test:", owner)
