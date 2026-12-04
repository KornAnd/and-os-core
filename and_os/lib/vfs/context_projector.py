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
from typing import List, Optional, Tuple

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
