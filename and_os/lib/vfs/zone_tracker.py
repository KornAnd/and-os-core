#!/usr/bin/env python3
"""
zone_tracker.py — Knowledge-zone directory lifecycle state for the VFS daemon.

A knowledge zone is a DIRECT CHILD of an island (scope B, user GO 13.14):
e.g. ``Nero/<zone>/``. When a NEW zone directory appears, the daemon must
ensure it owns a canonical CONTEXT.md map (ContextProjector.
ensure_zone_context) linked up to the island CONTEXT, and re-register the
CONTEXT registry.

State lives in the daemon's existing vfs_state.db (already registered in
etc/var_retention.json — no new data channel, Rule #72):

  zone_dir_state(dir_path PK, first_seen, action)  — known zone dirs
  zone_state_meta(key PK, value)                   — 'baseline_marked_at'

The FIRST scan against an empty baseline is a BASELINE run: every
then-existing zone directory is marked known WITHOUT creating anything
(the 107 pre-existing zone dirs measured 13.12 stay as-is). Only zones
born AFTER the baseline auto-create. This keeps the feature strictly
additive and reversible (Rule #53: nothing is moved or removed).

Restart-safe: state persists, so a daemon restart never re-triggers
creation for already-known directories.
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from typing import Callable, Iterable, List, Optional, Set, Tuple


class ZoneDirectoryTracker:
    """Persists the known set of knowledge-zone directories (depth 1 of
    each island) and diffs it against the live filesystem."""

    def __init__(self, db_path: str, vault_root: str,
                 ignore_dirs: Optional[Set[str]] = None):
        self.db_path = db_path
        self.vault_root = os.path.abspath(vault_root)
        self.ignore_dirs = set(ignore_dirs or ())
        self._ensure_schema()

    # -- schema ---------------------------------------------------------

    def _ensure_schema(self):
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS zone_dir_state ("
                " dir_path TEXT PRIMARY KEY,"
                " first_seen TEXT NOT NULL,"
                " action TEXT NOT NULL)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS zone_state_meta ("
                " key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.commit()
        finally:
            conn.close()

    # -- enumeration ----------------------------------------------------

    def current_zone_dirs(self, islands: Iterable[str]) -> List[str]:
        """Absolute paths of the direct child dirs of each island.

        Depth-1 only (scope B): sub-zones inside a zone are NOT zones —
        their files project into the nearest ancestor CONTEXT as before.
        Hidden dirs, symlinks and ignore_dirs members are skipped.
        """
        out: List[str] = []
        for island in islands:
            island_abs = os.path.join(self.vault_root, island)
            if not os.path.isdir(island_abs):
                continue
            try:
                entries = list(os.scandir(island_abs))
            except OSError as err:
                sys.stderr.write(
                    f"[zone_tracker] cannot scan {island_abs}: {err}\n")
                continue
            for e in entries:
                name = e.name
                if name.startswith(".") or name in self.ignore_dirs:
                    continue
                try:
                    # Real dirs only: a symlinked dir could point outside
                    # the island tree, and writing its CONTEXT.md through
                    # the link would mutate a foreign location.
                    if e.is_symlink() or not e.is_dir():
                        continue
                except OSError:
                    continue
                out.append(os.path.abspath(e.path))
        return out

    # -- scan / diff -----------------------------------------------------

    def scan(self, islands: Iterable[str],
             ensure_fn: Callable[[str], Tuple[bool, Optional[str]]]
             ) -> List[Tuple[str, str]]:
        """Diff current zone dirs against the persisted known set.

        ensure_fn(abs_dir) -> (created, ctx_path) must create the zone's
        CONTEXT.md (ContextProjector.ensure_zone_context).

        Returns [(vault_rel_dir, action)] for every dir acted on this
        scan: 'baseline' (first run, marked, nothing created), 'created'
        (new zone, map created), 'exists' (new zone, map already there)
        or 'refused' (creation refused — e.g. no ancestor CONTEXT; NOT
        recorded, retried on the next scan).

        A dir whose ensure_fn raises is NOT recorded (loud stderr) so the
        next scan retries it; other dirs are unaffected.
        """
        current = self.current_zone_dirs(islands)
        conn = sqlite3.connect(self.db_path)
        results: List[Tuple[str, str]] = []
        try:
            row = conn.execute(
                "SELECT value FROM zone_state_meta "
                "WHERE key = 'baseline_marked_at'").fetchone()
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if row is None:
                # Baseline run: mark everything, create nothing.
                for d in sorted(current):
                    conn.execute(
                        "INSERT OR IGNORE INTO zone_dir_state "
                        "VALUES (?, ?, ?)", (d, now, "baseline"))
                conn.execute(
                    "INSERT OR REPLACE INTO zone_state_meta VALUES (?, ?)",
                    ("baseline_marked_at", now))
                conn.commit()
                for d in sorted(current):
                    results.append(
                        (os.path.relpath(d, self.vault_root), "baseline"))
                return results
            known = {r[0] for r in conn.execute(
                "SELECT dir_path FROM zone_dir_state")}
            for d in sorted(current):
                if d in known:
                    continue
                try:
                    created, ctx_path = ensure_fn(d)
                except Exception as err:
                    sys.stderr.write(
                        f"[zone_tracker] ensure failed for {d}: {err} "
                        "(will retry next scan)\n")
                    continue
                if created:
                    action = "created"
                elif ctx_path:
                    action = "exists"
                else:
                    # W0-2 (13.14 audit): a REFUSED creation (e.g. no
                    # ancestor CONTEXT.md — Rule #76 fail-closed) is NOT
                    # recorded: the dir stays unknown and the next scan
                    # retries it. Recording the refusal would orphan the
                    # zone forever if its island gets its map later. The
                    # projector's refusal notice is already loud on stderr.
                    results.append(
                        (os.path.relpath(d, self.vault_root), "refused"))
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO zone_dir_state "
                    "VALUES (?, ?, ?)", (d, now, action))
                conn.commit()
                results.append(
                    (os.path.relpath(d, self.vault_root), action))
        finally:
            conn.close()
        return results

    # -- inspection (ops / tests) ----------------------------------------

    def known_dirs(self) -> List[str]:
        conn = sqlite3.connect(self.db_path)
        try:
            return [r[0] for r in conn.execute(
                "SELECT dir_path FROM zone_dir_state ORDER BY dir_path")]
        finally:
            conn.close()

    def is_baseline_marked(self) -> bool:
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                "SELECT 1 FROM zone_state_meta "
                "WHERE key = 'baseline_marked_at'").fetchone() is not None
        finally:
            conn.close()
