"""
sys_cli_gates.py — Governance-gate helpers extracted from sys_cli.py.

Extraction 13.12 (release wave): the sys_cli monolith crossed the Ring 2.6
long-file cap (2047 > 2000) after the kernel-audit honesty fixes; the
cohesive read-only permission-probe cluster moved here (Reuse->Compose —
the monolith already delegates commands to cli_subsystems).

Contents:
  - oc_permission_table_edit_bypass(): the 22.11-class wildcard edit-grant
    probe (read-only sqlite over the OpenCode permission table) consumed
    by `sys_cli hooks`.

Pure library module — no CLI entry, no side effects at import. sys_cli
imports and re-exports the name, so existing consumers and tests keep
their import path unchanged.
"""

import os
import pathlib
import sys
from typing import List, Optional


def oc_permission_table_edit_bypass(db_paths: Optional[tuple] = None) -> List[tuple]:
    """P1-2 (22.11 deep audit, AUDIT_SYSTEM_DEEP): detect 'Always allow'
    `edit *` grants in the OpenCode sqlite `permission` table.

    Such a grant SILENTLY disables the island ASK gate project-wide (only deny
    rules are immune — AGENTS.md 22.11 decision), which the JSON `permissions`
    arrays are blind to. That blind spot let `sys_cli hooks` print a false
    green while a live `edit *` row nullified all island asks (incident 22.11).

    Read-only. Returns [(db_path, row_id, resource), ...] for wildcard edit
    grants (action == 'edit' AND resource contains '*' or '?'). W-PATH-AUDIT
    R0 expansion (11.12): the exact-'*' form was the 22.11 incident, but any
    wildcard edit grant (edit Nero/*, edit Documents/**) nullifies the same
    island gate silently. Empty list = no bypass grant present.
    """
    if db_paths is None:
        env = os.environ.get("OC_PERMISSION_DB")
        if env:
            # os.pathsep-joined override (testability / non-standard layouts).
            db_paths = tuple(p for p in env.split(os.pathsep) if p)
        else:
            db_paths = (
                os.path.expanduser("~/.local/share/opencode/opencode.db"),
                os.path.expanduser("~/.local/share/opencode/opencode-.db"),
            )
    import sqlite3
    bypass: List[tuple] = []
    for db_path in db_paths:
        if not db_path or not os.path.exists(db_path):
            continue
        con = None
        try:
            # M-6 (13.12 kernel audit): percent-encode the path for the
            # SQLite URI — a db_path containing '#', '?' or '%' made the old
            # raw interpolation raise OperationalError, which the except below
            # SILENTLY skipped -> the hooks verdict printed a FALSE "no
            # wildcard grants" green (the 22.11 class this probe exists to
            # catch). pathlib.as_uri() encodes correctly.
            con = sqlite3.connect(pathlib.Path(db_path).as_uri() + "?mode=ro",
                                  uri=True, timeout=5)
            cur = con.execute("SELECT id, action, resource FROM permission")
            for row_id, action, resource in cur.fetchall():
                # W-PATH-AUDIT-1211 R0: any wildcard edit grant, not just '*'
                # M-6: `resource` can be NULL — `"*" in None` raises TypeError
                # (uncaught, crashing the hooks audit); guard it.
                if action == "edit" and resource is not None \
                        and ("*" in resource or "?" in resource):
                    bypass.append((db_path, row_id, resource))
        except sqlite3.Error as err:
            # M-6 (13.12 kernel audit): an unreadable/corrupt DB must NOT be
            # skipped silently — that produced the false "no wildcard grants"
            # green. Warn loudly so the verdict is honest about the gap.
            sys.stderr.write(
                f"[sys_cli:hooks] WARNING: permission DB {db_path} unreadable "
                f"({type(err).__name__}: {err}) — bypass check INCOMPLETE for "
                f"this DB (not a clean pass)\n")
            continue
        finally:
            if con is not None:
                con.close()
    return bypass