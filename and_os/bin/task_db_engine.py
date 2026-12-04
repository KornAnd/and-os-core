#!/usr/bin/env python3
"""
task_db_engine.py — Local Task Database and Vault Indexing Engine (SQLite Engine).

W7-REMOVE (POL-12, 02.12): the task tracker is DISABLED (the user GO
02.12 "remove the Tasks tab entirely and disable the tracking service").
  - index_vault() is now the HONEST no-op: the NO re-index, the NO new
    rows, the NO file writes.
  - and_os/var/task_vault.db is the FROZEN DEAD ARCHIVE (the user
    decision "do not delete the data" — the 9 tables the PRESERVED,
    the UNTOUCHED; the tasks rows the stale snapshot, not the live).
  - The CLI surface (the flags) is PRESERVED for the callers (the
    sys_cli sync / taskdb the run_script subprocess, the sys_cli.py
    the kernel-immutable): every verb the exit 0 + the honest
    DISABLED JSON, the 0 side effects.
  - The terminal backend (and_os/opt/terminal/, READ-ONLY) keeps
    serving the PRESENT/UNUSED task ops from the frozen archive via
    its own readers (the panel_sources read_pending_tasks).
"""

import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
import json
import argparse

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
DB_PATH = os.path.join(VAULT_ROOT, "and_os/var/task_vault.db")
CANVAS_PATH = os.path.join(VAULT_ROOT, "Nero/Dashboard.canvas")

# The W7-REMOVE honest marker (the K7 never-guess: the disabled is
# the DECLARED in the output, never the silent zero).
W7_REASON = ("W7-REMOVE (POL-12, 02.12): the task tracker is disabled "
             "(the user GO 02.12). The task_vault.db is the frozen "
             "dead archive (the user decision 'do not delete the "
             "data'); the data is the STALE snapshot, not the live "
             "state.")


def init_db():
    """The W7-REMOVE (POL-12): the no-op — the schema the FROZEN,
    the DB the UNTOUCHED (the NO create, the NO touch). Kept for
    the interface compatibility (the 0 callers after W7)."""
    return None


def index_vault():
    """The W7-REMOVE (POL-12): the HONEST no-op — the NO re-index,
    the NO new rows, the NO file writes. Returns the 0 (nothing
    indexed) — the callers the never the crashed (the sys_cli the
    rc-based, the 0 = the finished)."""
    return 0


def query_pending_tasks(domain=None):
    """The W7-REMOVE (POL-12): the NO read of the frozen archive as
    the live pending list (the stale data the misleading, the K7
    never-fabricate). Returns the empty list — the disabled is the
    DECLARED via the CLI JSON reason."""
    return []


def generate_dashboard_canvas():
    """The W7-REMOVE (POL-12): the NO write of the Nero canvas from
    the frozen archive (the stale data + the Vault island the NO
    undeclared writer). Returns the None."""
    return None


def _disabled_payload(extra=None):
    payload = {"status": "DISABLED", "w7_remove": True, "reason": W7_REASON}
    if extra:
        payload.update(extra)
    return payload


def main():
    parser = argparse.ArgumentParser(
        description="Task DB & Canvas Engine (the W7-REMOVE: the tracker DISABLED)")
    parser.add_argument("--index", action="store_true",
                        help="Index all Vault tasks into SQLite (the W7-REMOVE: the honest no-op)")
    parser.add_argument("--query-pending", action="store_true",
                        help="Print the unfinished tasks as JSON (the W7-REMOVE: the empty, the disabled)")
    parser.add_argument("--domain", type=str,
                        help="Filter by domain (the W7-REMOVE: the ignored)")
    parser.add_argument("--build-canvas", action="store_true",
                        help="Generate the Dashboard.canvas (the W7-REMOVE: the no-op)")

    args = parser.parse_args()

    if args.query_pending:
        print(json.dumps(_disabled_payload({"count": 0, "tasks": []}),
                         ensure_ascii=False, indent=2))
    elif args.build_canvas:
        print(json.dumps(_disabled_payload(), ensure_ascii=False, indent=2))
    else:
        # The --index / the default run (the sys_cli sync): the honest no-op.
        print(json.dumps(_disabled_payload({"indexed_tasks": 0}),
                         ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
