#!/usr/bin/env python3
"""
task_verify_cli.py — R3 Executable-Done CLI (task-graph verify contracts).
Part of AnD os v1.10.0 (and_os/bin/).

The R3 mechanism (guide-analysis 22.11): a P0/P1 task cannot be completed
without a verified contract - a registered verify_cmd that ran green and
recorded its evidence (output + timestamp). WIP=1 per project is enforced
at the Health Grid (Ring 2.8, task_verify_probe).

Usage:
  python3 task_verify_cli.py register --task "Ship the animatic" --cmd "pytest -q" [--domain mars] [--board Tasks/Mars.md]
  python3 task_verify_cli.py run --task "Ship the animatic" [--project mars]
  python3 task_verify_cli.py wip
  python3 task_verify_cli.py status [--task "text"]

The contract table lives in and_os/var/task_vault.db (task_verify) and
survives task re-indexing. Output: single JSON object (machine-readable).
Exit codes: 0 = executed (verdict inside the JSON), 2 = usage/lookup error.

W7-REMOVE (POL-12, 02.12): the task tracker is DISABLED (the user GO
02.12). The register / run verbs are the HONEST no-op stubs (the R3
contract the frozen: the NO new rows, the NO command run, the
task_vault.db the UNTOUCHED dead archive per the user decision
"do not delete the data"). The wip / status verbs the PRESERVED
(read-only over the frozen table — the Health Grid Ring 2.8 the
probe the 0 violations).
"""

import argparse
import json
import os
import sys

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "lib", "closed_loop"))
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

from tasks_router import TasksRouter, init_task_verify, DB_PATH  # noqa: E402


def _emit(payload, code=0):
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.exit(code)


def cmd_register(args):
    # The W7-REMOVE (POL-12): the honest no-op — the R3 contract
    # the frozen (the NO new rows, the archive the UNTOUCHED).
    _emit({"status": "error",
           "message": "W7-REMOVE (POL-12, 02.12): the task tracker is "
                      "disabled - the R3 contract is frozen (the NO new "
                      "rows, the task_vault.db the UNTOUCHED)."}, 2)


def cmd_run(args):
    # The W7-REMOVE (POL-12): the honest no-op — the R3 verification
    # the frozen (the NO command run, the archive the UNTOUCHED).
    _emit({"status": "error",
           "message": "W7-REMOVE (POL-12, 02.12): the task tracker is "
                      "disabled - the R3 verification is frozen (the "
                      "task_vault.db the UNTOUCHED)."}, 2)


def cmd_wip(args):
    violations = TasksRouter.wip_violations(DB_PATH)
    _emit({"status": "success", "wip_violations": violations,
           "wip_ok": not violations})


def cmd_status(args):
    import sqlite3
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        init_task_verify(DB_PATH)
        if args.task:
            rows = con.execute(
                "SELECT file_name, task_text, verify_cmd, domain, status, "
                "last_run_at FROM task_verify WHERE task_text LIKE ?",
                (f"%{args.task}%",)).fetchall()
        else:
            rows = con.execute(
                "SELECT file_name, task_text, verify_cmd, domain, status, "
                "last_run_at FROM task_verify ORDER BY task_text").fetchall()
    except sqlite3.Error as err:
        con.close()
        _emit({"status": "error", "message": f"task_verify unavailable: {err}"}, 2)
    con.close()
    contracts = [
        {"file_name": r[0], "task_text": r[1], "verify_cmd": r[2],
         "domain": r[3], "status": r[4], "last_run_at": r[5]} for r in rows
    ]
    _emit({"status": "success", "contracts": contracts})


def main():
    parser = argparse.ArgumentParser(
        description="R3 executable-done: task-graph verify_cmd contracts")
    sub = parser.add_subparsers(dest="verb", required=True)

    p_reg = sub.add_parser("register", help="Register the verify_cmd contract for a task")
    p_reg.add_argument("--task", required=True, help="Task text (matches the board line)")
    p_reg.add_argument("--cmd", required=True, help="Shell command; exit 0 = verified")
    p_reg.add_argument("--domain", help="Project/domain for the WIP=1 gate")
    p_reg.add_argument("--board", help="Board file (default Tasks/Tasks.md)")

    p_run = sub.add_parser("run", help="Run the registered verify_cmd, record evidence")
    p_run.add_argument("--task", required=True, help="Task text")
    p_run.add_argument("--project", help="Optional domain filter")

    sub.add_parser("wip", help="List WIP=1 violations (active contracts per project)")

    p_st = sub.add_parser("status", help="Show registered contracts")
    p_st.add_argument("--task", help="Optional task text filter")

    args = parser.parse_args()
    {"register": cmd_register, "run": cmd_run,
     "wip": cmd_wip, "status": cmd_status}[args.verb](args)


if __name__ == "__main__":
    main()
