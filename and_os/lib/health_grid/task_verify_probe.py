"""
task_verify_probe.py — Ring 2.8: Task-Graph Executable-Done Gate (R3).
Part of the Health Grid (and_os/lib/health_grid/).

Enforces the executable-done invariant (guide-analysis R3, 22.11) at the
system status surface:
  1. WIP=1 per project — a domain with more than one active (pending)
     verify contract is a defect (work must not fan out unverified).
The completion-time gate itself (P0/P1 tasks blocked without verified
evidence) lives in TasksRouter.complete_task; this probe makes violations
visible in the Grid (red line) instead of relying on discipline.

No fixtures: the live task DB is the SSoT.
"""

import os
import sqlite3
import sys

from and_os.lib.health_grid import BaseProbeResult

DB_REL_PATH = os.path.join("and_os", "var", "task_vault.db")


class TaskVerifyProbe:
    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True) -> BaseProbeResult:
        result = BaseProbeResult(name="Ring 2.8: Task-Graph Executable-Done Gate (R3)", ring=2)
        db_path = os.path.join(vault_root, DB_REL_PATH)
        if not os.path.exists(db_path):
            # No indexed task base = nothing to gate (fresh/standalone clone).
            result.details["skipped"] = "task_vault.db not present"
            result.details["wip_violations"] = 0
            result.issues_count = 0
            return result

        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            con.execute("SELECT 1 FROM task_verify LIMIT 1")
        except sqlite3.Error as err:
            # Table absent: R3 contracts not registered yet (pre-adoption).
            con.close()
            sys.stderr.write(f"[task_verify_probe] contract table unavailable ({err}); "
                             f"gate skipped\n")
            result.details["skipped"] = "task_verify table absent"
            result.details["wip_violations"] = 0
            result.issues_count = 0
            return result

        try:
            rows = con.execute(
                "SELECT domain, COUNT(*) FROM task_verify "
                "WHERE status='pending' AND domain IS NOT NULL "
                "GROUP BY domain HAVING COUNT(*) > 1").fetchall()
            verified = con.execute(
                "SELECT COUNT(*) FROM task_verify WHERE status='verified'").fetchone()[0]
        finally:
            con.close()

        issues = 0
        violations = [{"domain": d, "active_count": n} for d, n in rows]
        result.details["wip_violations"] = len(violations)
        result.details["verified_contracts"] = verified
        for v in violations:
            issues += 1
            result.errors.append(
                f"WIP=1 violated in domain '{v['domain']}': "
                f"{v['active_count']} active verify contracts "
                f"(only one feature may be active per project - R3)")
        if issues:
            result.passed = False
        result.issues_count = issues
        return result
