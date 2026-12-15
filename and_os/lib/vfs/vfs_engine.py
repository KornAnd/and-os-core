#!/usr/bin/env python3
"""
vfs_engine.py — Core SQLite State Engine for AnD os v1.10.0 Virtual File System.
Part of AnD os VFS Subsystem (and_os/lib/vfs/).

Features:
  - SQLite metadata index (~/.and_os/var/vfs_state.db, outside the Vault,
    Rule #71: rebuildable state does not live in the brain).
  - Instant file lookups (sub-5ms, zero disk thrashing).
  - Multi-island taxonomy classifier (Islands 1-8).
  - Frontmatter and title extractor for markdown files.
  - Differential change applier and atomic transactions.
"""

import os
import re
import time
import sqlite3
from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime, timedelta

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
try:
    from and_os.lib.core.root_config import resolve_pulsar_root
    PULSAR_ROOT = resolve_pulsar_root() or os.path.expanduser("./pulsar")
except Exception:
    PULSAR_ROOT = os.path.expanduser("./pulsar")
VAR_DIR = os.path.join(VAULT_ROOT, "and_os/var")
# Rule #71 (Vault Purity): the VFS index is rebuildable state and lives
# outside the Vault, in the system home.
VFS_STATE_DIR = os.path.expanduser(os.path.join("~", ".and_os", "var"))
DB_PATH = os.path.join(VFS_STATE_DIR, "vfs_state.db")
# 17.11 (Rule #72, data-growth bounding): soft-deleted rows (is_deleted=1)
# are physically purged after this many days, so the index does not grow
# with every file ever scanned. VACUUM alone only compacts; rows accumulate.
SOFT_DELETE_RETENTION_DAYS = 90

IGNORE_DIRS = {
    ".git", ".obsidian", ".trash", "Trash", ".space",
    ".opencode", "__pycache__", ".smart-env", ".makemd", "node_modules",
    ".venv", "venv", ".pytest_cache", ".next", "build", "dist",
    ".dev_snapshots"
}

IGNORE_FILES = {
    ".DS_Store", "desktop.ini", "thumbs.db"
}

# Volatile system zones (vault-relative path prefixes): runtime state, CoW
# checkpoints, test artifacts. These are NOT part of the knowledge graph:
# the VFS index and context projections must never index or link files under
# these zones (R3-AUTO-1: checkpoint .md copies leaked auto-links into the
# live CONTEXT.md maps).
VOLATILE_ZONES = (
    "and_os/var/",
    "and_os/tests/tmp/",
)

# 30.11 (link-autosystem fix): stable content subzones that stay
# projectable despite living inside a volatile parent. The R3-AUTO-1
# exclusion of and_os/var/ was correct for runtime state (checkpoints,
# shadows, logs), but and_os/var/audits/ holds durable system reports
# that Obsidian's graph renders as nodes: unprojected, they are permanent
# orphan islands (audit 30.11: 19 islanded reports, the red cluster in
# the graph). The default remains volatile; only an explicit entry here
# opts a subzone back into projection.
# 30.11 15:35 (GO follow-up, the operator: the graph files are still not
# linked): scratch
# notes and dev snapshots are authored content the user keeps, not
# machine state — unprojected they stay graph islands too. Opted in the
# same way; the R4 deletion path makes auto-link churn in these zones
# safe (trashed files are unprojected by the daemon).
# 02.12 (full audit F-D, the the operator GO, the
# best-architectural-way directive): dev_snapshots is BACK OUT — it is
# a grow+purge machine
# zone (var_retention: dev_flow_snapshots >14 days -> relocated), so a
# projected wikilink into it is guaranteed-dead at the next compact.
# The 30.11 GO's rationale ("authored content the user keeps") does
# not fit: dev_snapshots are dev_flow CoW checkpoints, and the zone's
# own map (and_os/CONTEXT.md) predates the opt-in with the "25.11 GO:
# no live-side links" invariant. scratch stays IN per the explicit
# 30.11 GO (pinned by test_context_projector_r4.py: the user's
# scratch notes are authored content). audits/ stays projectable
# (durable reports). The 22 stale dev_snapshots links were swept from
# and_os/CONTEXT.md in the same wave (dev_1796235464950).
PROJECTABLE_ZONES = (
    "and_os/var/audits/",
    "and_os/var/scratch/",
)

ISLAND_MAPPING = [
    ("Clippings", "Island 1 (Knowledge)"),
    ("Tags", "Island 1 (Knowledge)"),
    ("CG_core", "Island 2 (Consulting)"),
    ("Industry", "Island 2 (Consulting)"),
    ("Product", "Island 3 (Startup)"),
    ("Nero/ta_bu", "Island 3 (Startup)"),
    ("Story", "Island 4 (Narrative)"),
    ("Book", "Island 4 (Narrative)"),
    ("Nero/work", "Island 5 (Production)"),
    ("Tasks", "Island 5 (Production)"),
    ("Nero/profile", "Island 6 (Profile & Health)"),
    ("Nero", "Island 6 (Profile & Health)"),
    ("pulsar", "Island 7 (Pulsar Space)"),
    ("and_os/opt/apps", "Island 7 (Pulsar Space)"),
    ("and_os", "Island 8 (Kernel & Terminal)")
]


class VFSEngine:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self):
        # Explicit close (18.11 R6, F6): the sqlite3 context manager only
        # commits; in the golden build an unclosed connection leaks its 3
        # FDs for the process lifetime (see pulsar_bridge._get_connection).
        conn = self._get_connection()
        try:
            with conn:
                conn.execute("""
                CREATE TABLE IF NOT EXISTS vfs_files (
                    rel_path TEXT PRIMARY KEY,
                    parent_dir TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    extension TEXT NOT NULL,
                    island TEXT NOT NULL,
                    title TEXT,
                    tags TEXT,
                    size_bytes INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_vfs_parent ON vfs_files(parent_dir);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_vfs_island ON vfs_files(island);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_vfs_extension ON vfs_files(extension);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_vfs_filename ON vfs_files(filename);")

                conn.execute("""
                CREATE TABLE IF NOT EXISTS vfs_stats (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at TEXT
                );
                """)
        finally:
            conn.close()

    @staticmethod
    def classify_island(rel_path: str) -> str:
        norm = rel_path.replace("\\", "/").strip("/")
        for prefix, island in ISLAND_MAPPING:
            if norm == prefix or norm.startswith(prefix + "/"):
                return island
        return "Root / General"

    @staticmethod
    def extract_meta(abs_path: str) -> Tuple[Optional[str], List[str]]:
        """Extract title and tags from markdown files."""
        if not abs_path.endswith(".md") or not os.path.exists(abs_path):
            return None, []
        try:
            with open(abs_path, "r", encoding="utf-8", errors="ignore") as f:
                head = [f.readline() for _ in range(50)]
            text = "".join(head)
            
            # Extract tags
            tags = set(re.findall(r"(?:^|\s)#([a-zA-Zа-яА-Я0-9_\-\/]+)", text))
            
            # Extract Title: Frontmatter title or H1
            title = None
            fm_match = re.search(r"^title:\s*[\"']?([^\"'\n\r]+)[\"']?", text, re.MULTILINE)
            if fm_match:
                title = fm_match.group(1).strip()
            else:
                h1_match = re.search(r"^#\s+([^\n\r]+)", text, re.MULTILINE)
                if h1_match:
                    title = h1_match.group(1).strip()
                    
            return title, sorted(list(tags))
        except Exception:
            return None, []

    def index_file(self, abs_path: str, conn: Optional[sqlite3.Connection] = None) -> Optional[Dict[str, Any]]:
        """Index a single file into the database."""
        if not os.path.exists(abs_path):
            return None
        if PULSAR_ROOT and abs_path.startswith(PULSAR_ROOT):
            rel_path = "pulsar/" + os.path.relpath(abs_path, PULSAR_ROOT).replace("\\", "/")
        else:
            rel_path = os.path.relpath(abs_path, VAULT_ROOT).replace("\\", "/")
        parts = rel_path.split("/")
        if any(p in IGNORE_DIRS for p in parts[:-1]):
            return None
        filename = os.path.basename(abs_path)
        if filename in IGNORE_FILES or filename.startswith("."):
            return None

        stat = os.stat(abs_path)
        ext = os.path.splitext(filename)[1].lower()
        parent_dir = os.path.dirname(rel_path)
        island = self.classify_island(rel_path)
        title, tags = self.extract_meta(abs_path) if ext == ".md" else (None, [])
        tags_str = ",".join(tags)
        now_iso = datetime.now().isoformat()

        row = {
            "rel_path": rel_path,
            "parent_dir": parent_dir,
            "filename": filename,
            "extension": ext,
            "island": island,
            "title": title,
            "tags": tags_str,
            "size_bytes": stat.st_size,
            "mtime": stat.st_mtime,
            "is_deleted": 0,
            "updated_at": now_iso
        }

        should_close = False
        if conn is None:
            conn = self._get_connection()
            should_close = True

        try:
            conn.execute("""
            INSERT INTO vfs_files (
                rel_path, parent_dir, filename, extension, island, 
                title, tags, size_bytes, mtime, is_deleted, updated_at
            ) VALUES (
                :rel_path, :parent_dir, :filename, :extension, :island,
                :title, :tags, :size_bytes, :mtime, :is_deleted, :updated_at
            )
            ON CONFLICT(rel_path) DO UPDATE SET
                parent_dir = excluded.parent_dir,
                filename = excluded.filename,
                extension = excluded.extension,
                island = excluded.island,
                title = excluded.title,
                tags = excluded.tags,
                size_bytes = excluded.size_bytes,
                mtime = excluded.mtime,
                is_deleted = 0,
                updated_at = excluded.updated_at;
            """, row)
            if should_close:
                conn.commit()
            return row
        finally:
            if should_close:
                conn.close()

    def mark_deleted(self, rel_path: str, conn: Optional[sqlite3.Connection] = None) -> None:
        """Mark a file as deleted."""
        norm_rel = rel_path.replace("\\", "/").strip("/")
        now_iso = datetime.now().isoformat()
        should_close = False
        if conn is None:
            conn = self._get_connection()
            should_close = True

        try:
            conn.execute("""
            UPDATE vfs_files 
            SET is_deleted = 1, updated_at = ?
            WHERE rel_path = ?;
            """, (now_iso, norm_rel))
            if should_close:
                conn.commit()
        finally:
            if should_close:
                conn.close()

    def bootstrap_scan(self, target_dir: str = VAULT_ROOT) -> Dict[str, Any]:
        """Perform a full bootstrap scan of the vault."""
        t0 = time.time()
        scanned = 0
        conn = self._get_connection()
        try:
            with conn:
                conn.execute("CREATE TEMP TABLE IF NOT EXISTS temp_scanned_files (rel_path TEXT PRIMARY KEY);")
                conn.execute("DELETE FROM temp_scanned_files;")

                # Scan primary Vault Root
                for root, dirs, files in os.walk(target_dir):
                    dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                    for f in files:
                        if f in IGNORE_FILES or f.startswith("."):
                            continue
                        abs_p = os.path.join(root, f)
                        row = self.index_file(abs_p, conn=conn)
                        if row:
                            conn.execute("INSERT OR IGNORE INTO temp_scanned_files (rel_path) VALUES (?);", (row["rel_path"],))
                        scanned += 1

                # Scan secondary Pulsar Root if present
                if os.path.exists(PULSAR_ROOT) and target_dir == VAULT_ROOT:
                    for root, dirs, files in os.walk(PULSAR_ROOT):
                        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                        for f in files:
                            if f in IGNORE_FILES or f.startswith("."):
                                continue
                            abs_p = os.path.join(root, f)
                            row = self.index_file(abs_p, conn=conn)
                            if row:
                                conn.execute("INSERT OR IGNORE INTO temp_scanned_files (rel_path) VALUES (?);", (row["rel_path"],))
                            scanned += 1
                        
                # Mark files absent from disk as deleted
                now_iso = datetime.now().isoformat()
                conn.execute("""
                UPDATE vfs_files 
                SET is_deleted = 1, updated_at = ?
                WHERE is_deleted = 0 AND rel_path NOT IN (SELECT rel_path FROM temp_scanned_files);
                """, (now_iso,))

                conn.execute("""
                INSERT INTO vfs_stats (key, value, updated_at) 
                VALUES ('last_bootstrap_time', ?, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at;
                """, (str(time.time() - t0),))
        finally:
            conn.close()

        elapsed = time.time() - t0
        return {"scanned": scanned, "elapsed_seconds": round(elapsed, 3)}

    def find_files(self, query: str = "", island: Optional[str] = None, 
                   ext: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Fast instant search across the vault index."""
        conn = self._get_connection()
        try:
            conditions = ["is_deleted = 0"]
            params: List[Any] = []

            if query:
                conditions.append("(filename LIKE ? OR title LIKE ? OR tags LIKE ?)")
                q_wild = f"%{query}%"
                params.extend([q_wild, q_wild, q_wild])

            if island:
                conditions.append("island LIKE ?")
                params.append(f"%{island}%")

            if ext:
                if not ext.startswith("."):
                    ext = "." + ext
                conditions.append("extension = ?")
                params.append(ext.lower())

            sql = f"""
            SELECT rel_path, parent_dir, filename, island, title, tags, size_bytes, mtime, updated_at
            FROM vfs_files
            WHERE {" AND ".join(conditions)}
            ORDER BY mtime DESC
            LIMIT ?;
            """
            params.append(limit)
            cursor = conn.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def get_vfs_stats(self) -> Dict[str, Any]:
        """Return high-level statistics of the virtual file system."""
        conn = self._get_connection()
        try:
            total_active = conn.execute("SELECT COUNT(*) FROM vfs_files WHERE is_deleted = 0;").fetchone()[0]
            md_active = conn.execute("SELECT COUNT(*) FROM vfs_files WHERE is_deleted = 0 AND extension = '.md';").fetchone()[0]
            deleted_cnt = conn.execute("SELECT COUNT(*) FROM vfs_files WHERE is_deleted = 1;").fetchone()[0]
            
            islands_stat = {}
            for row in conn.execute("SELECT island, COUNT(*) as cnt FROM vfs_files WHERE is_deleted = 0 GROUP BY island;"):
                islands_stat[row["island"]] = row["cnt"]
                
            return {
                "total_files": total_active,
                "markdown_notes": md_active,
                "deleted_marked": deleted_cnt,
                "islands_breakdown": islands_stat,
                "db_path": self.db_path
            }
        finally:
            conn.close()


def purge_soft_deleted(db_path: str = DB_PATH,
                       retention_days: int = SOFT_DELETE_RETENTION_DAYS) -> int:
    """Physically remove vfs_files rows that have been soft-deleted
    (is_deleted=1) for at least retention_days (17.11, Rule #72
    data-growth bounding). Without this, the index grows with every file
    ever scanned: VACUUM only reclaims space, rows accumulate forever.

    Returns the number of purged rows. A missing DB is a no-op (0).
    """
    if not os.path.exists(db_path):
        return 0
    cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat()
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM vfs_files WHERE is_deleted = 1 AND updated_at < ?",
            (cutoff,))
        return cur.rowcount


if __name__ == "__main__":
    engine = VFSEngine()
    res = engine.bootstrap_scan()
    print("Bootstrap complete:", res)
    stats = engine.get_vfs_stats()
    print("VFS Stats:", stats)
