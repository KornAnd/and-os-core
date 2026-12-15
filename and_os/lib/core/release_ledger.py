#!/usr/bin/env python3
"""
and_os/lib/core/release_ledger.py — High-Performance SQLite Release Ledger & Version Sentinel.
Part of AnD os Core Infrastructure.

Principles:
  - Source of Truth: SQLite database (and_os/var/system_ledger.db) for ACID persistence.
  - Dual-speed projection: Auto-generates human-readable and_os/etc/RELEASE_LEDGER.json
    and and_os/etc/CHANGELOG.md upon any mutation.
  - Zero-token recall: Provides compact 1-line L1 release summary for MOTD & rules_fast_index.
  - Pre-flight parity guard: Verifies system.json version matches ledger HEAD.
"""

import os
import re
import sys
import json
import sqlite3
import subprocess
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

# R-1 (13.12 kernel audit): canonical release-version form (the ledger
# HEAD is the parity sentinel — arbitrary text must not become it).
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "../../.."))
DB_PATH = os.path.join(VAULT_ROOT, "and_os/var/system_ledger.db")
JSON_PATH = os.path.join(VAULT_ROOT, "and_os/etc/RELEASE_LEDGER.json")
CHANGELOG_MD_PATH = os.path.join(VAULT_ROOT, "and_os/etc/CHANGELOG.md")
SYSTEM_JSON_PATH = os.path.join(VAULT_ROOT, "system.json")


def get_db_connection() -> sqlite3.Connection:
    """Returns a NEW per-call connection with WAL mode enabled.

    The connection object is NOT thread-safe (no check_same_thread=False,
    no internal locking): callers must not share one connection across
    threads. WAL provides file-level read/write concurrency between
    separate connections, not thread-safety of a single connection."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db() -> None:
    """Initializes release ledger schema."""
    with get_db_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS system_releases (
                version TEXT PRIMARY KEY,
                release_date TEXT NOT NULL,
                release_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                changes_json TEXT NOT NULL,
                git_commit_sha TEXT,
                affected_components TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        conn.commit()


def get_current_git_sha() -> str:
    """Retrieves current commit hash or returns sovereign vault marker."""
    git_dir = os.path.join(VAULT_ROOT, ".git")
    if os.path.exists(git_dir):
        try:
            res = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=VAULT_ROOT,
                capture_output=True,
                text=True,
                timeout=2.0
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return "sovereign_vault"



def record_release(
    version: str,
    summary: str,
    changes: List[str],
    release_type: str = "MINOR",
    release_date: Optional[str] = None,
    affected_components: Optional[str] = None,
    git_sha: Optional[str] = None
) -> Dict[str, Any]:
    """
    Records a release entry into SQLite and syncs JSON + CHANGELOG projections.

    VERSION HONESTY (R-1, 13.12 kernel audit): the ledger HEAD is the
    parity sentinel — verify_release_parity() compares it against
    system.json. Pre-fix ANY caller-supplied string became the sentinel
    unvalidated. This guard enforces the canonical X.Y.Z form (fail
    closed on anything else); semantic correctness of the number itself
    stays the CALLER's responsibility — the parity guard is the
    enforcement point that catches a wrong-but-well-formed sentinel.
    """
    # R-1 (13.12 kernel audit): canonical semver form only.
    if not isinstance(version, str) or not _SEMVER_RE.match(version):
        raise ValueError(
            f"record_release: version {version!r} is not a canonical "
            f"X.Y.Z semver — the ledger HEAD is the parity sentinel and "
            f"must not be arbitrary text."
        )
    init_db()
    r_date = release_date or datetime.now().strftime("%Y-%m-%d")
    sha = git_sha or get_current_git_sha()
    aff = affected_components or "core"

    with get_db_connection() as conn:
        # R-3 (13.12 kernel audit): INSERT OR REPLACE silently DESTROYED
        # row history (no append-only trail; created_at reset on every
        # correction). The outgoing row is now preserved in
        # system_releases_history BEFORE the replace — primary-table reads
        # unchanged, the audit trail survives.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS system_releases_history (
                version TEXT NOT NULL,
                release_date TEXT,
                release_type TEXT,
                summary TEXT,
                changes_json TEXT,
                git_commit_sha TEXT,
                affected_components TEXT,
                original_created_at TIMESTAMP,
                replaced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            INSERT INTO system_releases_history
                (version, release_date, release_type, summary, changes_json,
                 git_commit_sha, affected_components, original_created_at)
            SELECT version, release_date, release_type, summary, changes_json,
                   git_commit_sha, affected_components, created_at
            FROM system_releases WHERE version = ?
        """, (version,))
        conn.execute("""
            INSERT OR REPLACE INTO system_releases 
            (version, release_date, release_type, summary, changes_json, git_commit_sha, affected_components)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (version, r_date, release_type, summary, json.dumps(changes, ensure_ascii=False), sha, aff))
        conn.commit()

    # Re-project to JSON and Markdown
    sync_projections()

    return {
        "success": True,
        "version": version,
        "date": r_date,
        "summary": summary,
        "changes_count": len(changes),
        "sha": sha
    }


def get_latest_release() -> Optional[Dict[str, Any]]:
    """Fetches the most recent release entry from the database."""
    init_db()
    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM system_releases ORDER BY release_date DESC, rowid DESC LIMIT 1;")
        row = cur.fetchone()
        if not row:
            return None
        return {
            "version": row["version"],
            "release_date": row["release_date"],
            "release_type": row["release_type"],
            "summary": row["summary"],
            "changes": json.loads(row["changes_json"]),
            "git_commit_sha": row["git_commit_sha"],
            "affected_components": row["affected_components"]
        }


def get_compact_motd_summary() -> str:
    """Returns a token-efficient single-line summary (<30 tokens) for MOTD and agent headers."""
    latest = get_latest_release()
    if not latest:
        return "AnD os v1.10.0 (Production Release)"
    return f"v{latest['version']} ({latest['release_date']}): {latest['summary']}"


def list_releases(limit: int = 10) -> List[Dict[str, Any]]:
    """Returns all releases ordered by date descending."""
    init_db()
    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM system_releases ORDER BY release_date DESC, rowid DESC LIMIT ?;", (limit,))
        rows = cur.fetchall()
        result = []
        for r in rows:
            result.append({
                "version": r["version"],
                "release_date": r["release_date"],
                "release_type": r["release_type"],
                "summary": r["summary"],
                "changes": json.loads(r["changes_json"]),
                "git_commit_sha": r["git_commit_sha"],
                "affected_components": r["affected_components"]
            })
        return result


def sync_projections() -> None:
    """Generates RELEASE_LEDGER.json and CHANGELOG.md from SQLite source of truth."""
    releases = list_releases(limit=100)
    if not releases:
        return

    latest = releases[0]
    payload = {
        "activeVersion": latest["version"],
        "releaseDate": latest["release_date"],
        "status": "PRODUCTION_RELEASE",
        "releases": releases
    }

    # 1. Update RELEASE_LEDGER.json
    try:
        os.makedirs(os.path.dirname(JSON_PATH), exist_ok=True)
        with open(JSON_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
    except OSError as e:
        sys.stderr.write(f"[release_ledger] Warning writing JSON: {e}\n")

    # 2. Update CHANGELOG.md
    try:
        md_lines = [
            "# AnD os System Changelog & Version History",
            "",
            "> Single Source of Truth: `and_os/var/system_ledger.db` | Dual-Speed Projection: `RELEASE_LEDGER.json`",
            "",
            f"**Current Production Version:** `v{latest['version']}` ({latest['release_date']})",
            "",
            "---",
            ""
        ]
        for rel in releases:
            md_lines.append(f"## v{rel['version']} — {rel['release_date']} ({rel['release_type']})")
            md_lines.append(f"**Summary:** {rel['summary']}")
            if rel.get("git_commit_sha"):
                md_lines.append(f"*Commit:* `{rel['git_commit_sha']}` | *Components:* `{rel.get('affected_components', 'all')}`")
            md_lines.append("")
            md_lines.append("### Key Changes:")
            for ch in rel["changes"]:
                md_lines.append(f"- {ch}")
            md_lines.append("")
            md_lines.append("---")
            md_lines.append("")

        with open(CHANGELOG_MD_PATH, "w", encoding="utf-8") as f:
            f.write("\n".join(md_lines))
    except OSError as e:
        sys.stderr.write(f"[release_ledger] Warning writing CHANGELOG: {e}\n")

    # 3. Synchronize rules_fast_index.json
    try:
        compiler_path = os.path.join(VAULT_ROOT, "and_os/bin/rules_compiler.py")
        if os.path.exists(compiler_path):
            import importlib.util
            spec = importlib.util.spec_from_file_location("rules_compiler", compiler_path)
            rc_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(rc_mod)
            rc_mod.compile_rules_index()
    except Exception as e:
        sys.stderr.write(f"[release_ledger] Warning compiling rules index: {e}\n")


def seed_from_existing_json() -> None:
    """Seeds SQLite DB from existing RELEASE_LEDGER.json if DB is empty."""
    init_db()
    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) as cnt FROM system_releases;")
        count = cur.fetchone()["cnt"]
        if count > 0:
            return  # Already seeded

    if os.path.exists(JSON_PATH):
        try:
            with open(JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            for r in reversed(data.get("releases", [])):
                record_release(
                    version=r["version"],
                    summary=r.get("summary", ""),
                    changes=r.get("changes", []),
                    release_type=r.get("type", "MINOR"),
                    release_date=r.get("date", datetime.now().strftime("%Y-%m-%d")),
                    affected_components="core"
                )
            print(f"[release_ledger] Seeded {len(data.get('releases', []))} releases into SQLite.")
        except Exception as e:
            sys.stderr.write(f"[release_ledger] Error seeding DB: {e}\n")


def verify_release_parity() -> Tuple[bool, str]:
    """
    Verifies that system.json version matches ledger HEAD version.
    Used in sys_cli verify Phase 8.
    """
    latest = get_latest_release()
    if not latest:
        # Attempt auto-seed if RELEASE_LEDGER.json is present
        if os.path.exists(JSON_PATH):
            seed_from_existing_json()
            latest = get_latest_release()
        
        if not latest:
            # R-2 (13.12 kernel audit): fail CLOSED. The pre-fix fallback
            # returned True from system.json ALONE — a fabricated green
            # with NOTHING compared ("parity guard fails open when the
            # ledger is empty"). Unverifiable parity is a FAILURE, loudly;
            # it is not a pass.
            return False, (
                "Release ledger is empty (auto-seed found no usable "
                "RELEASE_LEDGER.json) — parity CANNOT be verified; "
                "fail-closed, not a pass."
            )

    ledger_ver = latest["version"]
    system_json_ver = None
    if os.path.exists(SYSTEM_JSON_PATH):
        try:
            with open(SYSTEM_JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                system_json_ver = data.get("version")
        except Exception as e:
            return False, f"Failed to read system.json: {e}"

    # R-2: an unreadable/absent version field is NOT a parity match —
    # the pre-fix code compared against None and could report "vNone".
    if system_json_ver is None:
        return False, (
            "system.json has no readable 'version' field — parity "
            "unverifiable (fail closed)."
        )

    if ledger_ver != system_json_ver:
        return False, f"Version mismatch: system.json is '{system_json_ver}', but ledger HEAD is '{ledger_ver}'"

    return True, f"Version parity verified: v{ledger_ver}"
