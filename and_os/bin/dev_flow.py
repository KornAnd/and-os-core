#!/usr/bin/env python3
"""
dev_flow.py — Modular CLI orchestrator for strict step-by-step development in AnD os.
Manages the development session via a deterministic FSM and a temporary .dev_session.json.

Commands:
  init         -- Initialize the task session
  lock-spec    -- Freeze spec invariants (goal, prohibitions, acceptance)
  plan         -- Load and validate the phase DAG
  step-begin   -- Start step execution (creates a snapshot for rollback)
  step-verify  -- Run the step test/check (Circuit Breaker Stop-on-3 protection)
  step-finish  -- Finish the step and move to the next
  rollback     -- Immediate rollback of the current step's files from the snapshot
  status       -- Show the current session state
  finish       -- Complete the task and generate an honest DEV_PROTOCOL report
"""

import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
import os
import sys
from pathlib import Path
_vroot = str(Path(__file__).resolve().parents[2])
if _vroot not in sys.path:
    sys.path.insert(0, _vroot)
from and_os.lib.core.vault_safe_io import vault_safe_write

import json
import argparse
import time
from typing import Dict, Any, List, Optional

# Module imports
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
AND_OS_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
DEV_FLOW_LIB = os.path.join(AND_OS_ROOT, "lib", "dev_flow")
if DEV_FLOW_LIB not in sys.path:
    sys.path.insert(0, DEV_FLOW_LIB)

from contract_guard import ContractGuard
from dag_engine import DAGEngine
from isolation_guard import IsolationGuard
from verifier import Verifier
from report_generator import ReportGenerator, resolve_report_path

DEFAULT_SESSION_FILE = ".dev_session.json"
SNAPSHOT_DIR = os.path.join("and_os", "var", "dev_snapshots")

# R17 (24.11, the operator GO): per-session state root (machine zone, outside the
# vault). The CWD singleton .dev_session.json was a race hazard across
# parallel dev sessions (R15-D finding); an in-flight legacy CWD session is
# still honored so pre-R17 sessions keep working unchanged.
DEVFLOW_STATE_ROOT = os.environ.get("AND_DEVFLOW_STATE_ROOT") or os.path.expanduser(
    os.path.join("~", ".and_os", "var", "devflow"))


def session_path_for(session_id: str) -> str:
    """Per-session state file: <DEVFLOW_STATE_ROOT>/<session_id>.json."""
    return os.path.join(DEVFLOW_STATE_ROOT, f"{session_id}.json")


def _legacy_session_path() -> str:
    return os.path.abspath(DEFAULT_SESSION_FILE)


def _is_active_session(path: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    # S-17 (25.11): plan files (steps.json / *_steps.json, JSON lists) live
    # in the same directory; only dict-shaped session files can be active.
    if not isinstance(data, dict):
        return False
    return data.get("state") != "FINISHED"


def resolve_session_path(args) -> Optional[str]:
    """Resolve the session file for this invocation (R17 per-session mode).

    Priority: explicit --session > legacy CWD file (backward compatible,
    deprecation notice on stderr) > the single ACTIVE session in
    DEVFLOW_STATE_ROOT (auto-pick). None when nothing is resolvable.
    """
    explicit = getattr(args, "session", None)
    if explicit:
        if explicit.endswith(".json"):
            return os.path.abspath(explicit)
        return session_path_for(explicit)
    # A legacy CWD singleton is honored ONLY while it is an in-flight
    # session: a FINISHED legacy file must not hijack new commands
    # (24.11 live bug: lock-spec without --session re-armed a finished
    # legacy session).
    legacy = _legacy_session_path()
    if os.path.exists(legacy) and _is_active_session(legacy):
        print(f"[dev_flow] note: using the legacy CWD {DEFAULT_SESSION_FILE} "
              f"(deprecated since R17; per-session state lives in "
              f"{DEVFLOW_STATE_ROOT} — pass --session <id>)", file=sys.stderr)
        return legacy
    if os.path.isdir(DEVFLOW_STATE_ROOT):
        active = sorted(
            os.path.join(DEVFLOW_STATE_ROOT, f)
            for f in os.listdir(DEVFLOW_STATE_ROOT)
            if f.endswith(".json") and _is_active_session(
                os.path.join(DEVFLOW_STATE_ROOT, f)))
        if len(active) == 1:
            return active[0]
    return None
# Rule #75 (2-attempt loop breaker, 23.11 enforcement): after this many
# failed attempts of a step, the NEXT step-verify is blocked (exit 43)
# unless it carries an explicit --new-hypothesis. Hard Stop-on-3 (Rule #61,
# exit 42 + rollback) remains the defensive backstop.
RULE75_LOOP_BREAK_ATTEMPTS = 2
RULE75_BLOCK_EXIT = 43


def load_session(path: str = DEFAULT_SESSION_FILE) -> Dict[str, Any]:
    if path is None or not os.path.exists(path):
        print("[ERROR] No dev session resolvable. Run 'init' first, or pass "
              "--session <id> (see the init output session_file).", file=sys.stderr)
        sys.exit(1)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_session(session: Dict[str, Any], path: str = DEFAULT_SESSION_FILE):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(session, f, ensure_ascii=False, indent=2)


def cmd_init(args):
    session = {
        "session_id": f"dev_{int(os.times()[4] * 1000)}",
        "task": args.task,
        "state": "INIT",
        "invariants": {},
        "circuit_breaker": {
            "max_retries": 3,
            "current_step_retries": 0,
            "total_failures": 0
        },
        "snapshot_map": {},
        "dag": [],
        "current_step_id": None,
        "verification_log": [],
        "unverified_items": []
    }
    legacy = _legacy_session_path()
    if os.path.exists(legacy) and _is_active_session(legacy):
        # Backward compatibility: an in-flight legacy session keeps its path
        # so pre-R17 parallel sessions do not change behavior mid-work.
        path = legacy
        print(f"[dev_flow] note: active legacy CWD {DEFAULT_SESSION_FILE} "
              f"found — keeping the legacy path {legacy} (per-session mode: "
              f"pass --session <id>)", file=sys.stderr)
    else:
        os.makedirs(DEVFLOW_STATE_ROOT, exist_ok=True)
        path = session_path_for(session["session_id"])
    save_session(session, path)
    print(json.dumps({"status": "OK", "state": "INIT",
                      "session_id": session["session_id"],
                      "session_file": path}))


def cmd_lock_spec(args):
    path = resolve_session_path(args)
    session = load_session(path)
    invariants = {
        "goal": args.goal,
        "forbidden": args.forbidden if isinstance(args.forbidden, list) else [x.strip() for x in args.forbidden.split(";")],
        "acceptance_criteria": args.acceptance
    }
    errors = ContractGuard.validate_invariants(invariants)
    if errors:
        print(json.dumps({"status": "ERROR", "errors": errors}), file=sys.stderr)
        sys.exit(2)
        
    session["invariants"] = invariants
    session["state"] = "SPEC_LOCKED"
    save_session(session, path)
    print(json.dumps({"status": "OK", "state": "SPEC_LOCKED", "invariants": invariants}))


def cmd_plan(args):
    path = resolve_session_path(args)
    session = load_session(path)
    if session.get("state") not in ["SPEC_LOCKED", "PLAN_READY"]:
        print(json.dumps({"status": "ERROR", "message": "Spec must be locked before planning!"}), file=sys.stderr)
        sys.exit(2)
        
    with open(args.file, "r", encoding="utf-8") as f:
        steps = json.load(f)
        
    errors = DAGEngine.validate_dag(steps)
    if errors:
        print(json.dumps({"status": "ERROR", "errors": errors}), file=sys.stderr)
        sys.exit(2)
        
    parallel_analysis = DAGEngine.analyze_parallel_safety(steps)
    
    # Initialize steps state
    for s in steps:
        s["status"] = "PENDING"
        s["attempts"] = 0
        
    session["dag"] = steps
    session["state"] = "PLAN_READY"
    session["parallel_safety"] = parallel_analysis
    save_session(session, path)
    print(json.dumps({
        "status": "OK",
        "state": "PLAN_READY",
        "total_steps": len(steps),
        "parallel_safety": parallel_analysis
    }))


def _preflight_recall(query, limit=3):
    """The Pre-flight Recall hook (10.12 W-AUDIT-REMEDIATION r4, the m4~0
    fix — the operator GO 10.12, per the supervisor recommendation): the rule's
    "before solving a
    complex task, invoke memory (sys_cli find)" made DETERMINISTIC — the
    7d knowledge-reuse window was 0% because recall relied on agent memory.
    Fires automatically at step-begin, surfaces the learned traps for the
    step's topic, stores them in the session. FAIL-OPEN by design: any
    error/timeout -> {} (recall is a bonus, never a gate — a knowledge-DB
    hiccup must not block step execution)."""
    q = (query or "").strip()
    if not q:
        return {}
    try:
        import subprocess
        sys_cli = os.path.join(SCRIPT_DIR, "sys_cli.py")
        out = subprocess.run(
            [sys.executable, "-B", sys_cli, "find", q,
             "--limit", str(limit)],
            capture_output=True, text=True, timeout=10, cwd=_vroot)
        if out.returncode != 0 or not out.stdout.strip():
            return {}
        return {"query": q, "results": out.stdout.strip()[:2000]}
    except Exception:  # noqa: BLE001 — the fail-open contract above
        return {}


def cmd_step_begin(args):
    path = resolve_session_path(args)
    session = load_session(path)
    sid = args.id
    target_step = next((s for s in session.get("dag", []) if s["id"] == sid), None)
    if not target_step:
        print(json.dumps({"status": "ERROR", "message": f"Step ID '{sid}' not found in DAG"}), file=sys.stderr)
        sys.exit(2)
        
    # Create file snapshot before edits
    target_files = target_step.get("target_files", [])
    backup_map = IsolationGuard.create_snapshot(os.getcwd(), target_files, SNAPSHOT_DIR)
    # Rule #72: bound the snapshot channel (registered in etc/var_retention.json,
    # id "dev_flow_snapshots") — stale entries are relocated to .trash/.
    IsolationGuard.evict_stale_snapshots(SNAPSHOT_DIR, os.path.join(os.getcwd(), ".trash"))
    
    # The Pre-flight Recall hook (r4): automatic knowledge recall for the
    # step's topic — deterministic, fail-open (see _preflight_recall).
    recall = _preflight_recall(target_step.get("title") or session.get("task", ""))
    
    # A1 (10.12 W-SYSTEM-HARDENING): log the recall as skill="memory", making
    # knowledge reuse TRACKABLE in telemetry + giving the memory skill usage
    # visibility (it was the never-logged skill — recall IS its function). An
    # invoke-type line: it does NOT interact with m4 (which counts task-type
    # result=="reused", an uninstrumented signal — documented in the hardening
    # report). Best-effort, non-silent; never loses the recall result.
    if recall:
        try:
            if SCRIPT_DIR not in sys.path:
                sys.path.insert(0, SCRIPT_DIR)
            from cli_subsystems.base import auto_log_telemetry
            auto_log_telemetry("Pre-flight recall", skill="memory")
        except Exception as log_err:  # noqa: BLE001 — best-effort, non-silent
            sys.stderr.write("dev_flow: recall logging skipped (%s)\n"
                             % type(log_err).__name__)
    
    session["current_step_id"] = sid
    session["snapshot_map"] = backup_map
    session["circuit_breaker"]["current_step_retries"] = target_step.get("attempts", 0)
    session["recalled_traps"] = recall
    target_step["status"] = "IN_PROGRESS"
    session["state"] = "STEP_IN_PROGRESS"
    
    save_session(session, path)
    print(json.dumps({
        "status": "OK",
        "state": "STEP_IN_PROGRESS",
        "current_step": sid,
        "backed_up_files": list(backup_map.keys()),
        "recalled_traps": recall
    }))


def cmd_step_verify(args):
    path = resolve_session_path(args)
    session = load_session(path)
    sid = session.get("current_step_id")
    if not sid:
        print(json.dumps({"status": "ERROR", "message": "No active step in progress!"}), file=sys.stderr)
        sys.exit(2)
        
    target_step = next((s for s in session.get("dag", []) if s["id"] == sid), None)
    attempts = target_step.get("attempts", 0)
    new_hypothesis = getattr(args, "new_hypothesis", None)

    # Rule #75 enforcement (23.11, closeout S5): the 2-attempt loop breaker
    # as a machine gate. After 2 failed attempts, a 3rd step-verify of the
    # same step is BLOCKED (non-destructive: no execution, no rollback)
    # unless it carries an explicit new hypothesis — the rule's exception
    # clause: a deliberate repeat on a genuinely changed strategy does not
    # accumulate. The block message demands the blocker disclosure
    # (what failed, what was observed, which hypotheses were refuted).
    if attempts >= RULE75_LOOP_BREAK_ATTEMPTS and not new_hypothesis:
        session["state"] = "STEP_BLOCKED_LOOP"
        save_session(session, path)
        print(json.dumps({
            "status": "STEP_BLOCKED_LOOP",
            "step_id": sid,
            "rule": 75,
            "attempts": attempts,
            "message": (
                "Rule #75 (2-attempt loop breaker): the 3rd step-verify of "
                "this step is blocked. Disclose the blocker (what failed, "
                "what was observed, which hypotheses were refuted) and "
                "either ask Andrei or continue with "
                "--new-hypothesis '<explicitly different strategy>' "
                "(resets the counter and is recorded on the step)."),
            "hypotheses": target_step.get("hypotheses", []),
        }), file=sys.stderr)
        sys.exit(RULE75_BLOCK_EXIT)

    if new_hypothesis:
        target_step.setdefault("hypotheses", []).append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "text": str(new_hypothesis),
        })
        target_step["attempts"] = 0

    target_step["attempts"] = target_step.get("attempts", 0) + 1
    session["circuit_breaker"]["current_step_retries"] = target_step["attempts"]
    session["state"] = "STEP_IN_PROGRESS"
    
    # Check circuit breaker limit
    if Verifier.check_circuit_breaker(target_step["attempts"]):
        session["circuit_breaker"]["total_failures"] += 1
        session["state"] = "CIRCUIT_BREAKER_TRIGGERED"
        # Automatic rollback upon circuit breaker
        restored = IsolationGuard.rollback(session.get("snapshot_map", {}))
        save_session(session, path)
        print(json.dumps({
            "status": "CIRCUIT_BREAKER_TRIGGERED",
            "message": f"Hard Stop-on-3 reached for step '{sid}'! Files automatically restored.",
            "restored_files": restored,
            "attempts": target_step["attempts"]
        }), file=sys.stderr)
        sys.exit(42)
        
    # Execute verification
    # 22.11 gate-integrity: full-suite verify_cmds exceed the 120s default;
    # the timeout is overridable per invocation or per step (verify_timeout).
    cmd = args.cmd or target_step.get("verify_cmd")
    timeout_sec = args.timeout or target_step.get("verify_timeout") or 120
    res = Verifier.execute_verification(cmd, os.getcwd(), timeout_sec=timeout_sec)
    
    log_entry = {
        "step_id": sid,
        "cmd": cmd,
        "exit_code": res["exit_code"],
        "duration_sec": res["duration_sec"],
        "success": res["success"],
        "timeout": res.get("timeout", False),
        "stderr": (res.get("stderr") or "")[-500:]
    }
    session["verification_log"].append(log_entry)
    
    if not res["success"]:
        save_session(session, path)
        failure_payload = {
            "status": "STEP_VERIFY_FAILED",
            "step_id": sid,
            "attempts": target_step["attempts"],
            "remaining_retries": 3 - target_step["attempts"],
            "stderr": res["stderr"]
        }
        if target_step["attempts"] >= RULE75_LOOP_BREAK_ATTEMPTS:
            failure_payload["rule_75"] = (
                "2-attempt limit reached: the next step-verify without "
                "--new-hypothesis will be BLOCKED (exit 43, Rule #75)")
        print(json.dumps(failure_payload))
        sys.exit(3)
        
    save_session(session, path)
    print(json.dumps({
        "status": "STEP_VERIFY_SUCCESS",
        "step_id": sid,
        "duration_sec": res["duration_sec"],
        "exit_code": res["exit_code"]
    }))


def cmd_step_finish(args):
    path = resolve_session_path(args)
    session = load_session(path)
    sid = session.get("current_step_id")
    if not sid:
        print(json.dumps({"status": "ERROR", "message": "No active step to finish!"}), file=sys.stderr)
        sys.exit(2)

    # Gate Integrity (22.11): a step may only be finished after a GREEN
    # step-verify. Finishing an unverified or failed step is refused -
    # previously the engine marked the step COMPLETED regardless, which
    # silently inverted the TDD contract (verified = state, not claim).
    step_logs = [l for l in session.get("verification_log", []) if l.get("step_id") == sid]
    if not step_logs or not step_logs[-1].get("success"):
        print(json.dumps({
            "status": "ERROR",
            "message": f"Step '{sid}' has no GREEN step-verify in the verification "
                       f"log - run step-verify first (Gate Integrity, 22.11)"
        }), file=sys.stderr)
        sys.exit(3)

    target_step = next((s for s in session.get("dag", []) if s["id"] == sid), None)
    target_step["status"] = "COMPLETED"
    session["current_step_id"] = None
    session["snapshot_map"] = {}
    session["circuit_breaker"]["current_step_retries"] = 0
    
    # Check if all completed
    all_done = all(s.get("status") == "COMPLETED" for s in session.get("dag", []))
    session["state"] = "ALL_STEPS_COMPLETED" if all_done else "STEP_COMPLETED"
    
    save_session(session, path)
    print(json.dumps({
        "status": "OK",
        "state": session["state"],
        "finished_step": sid,
        "all_completed": all_done
    }))


def cmd_rollback(args):
    path = resolve_session_path(args)
    session = load_session(path)
    backup_map = session.get("snapshot_map", {})
    restored = IsolationGuard.rollback(backup_map)
    session["state"] = "ROLLED_BACK"
    save_session(session, path)
    print(json.dumps({
        "status": "OK",
        "state": "ROLLED_BACK",
        "restored_files": restored
    }))


def cmd_finish(args):
    path = resolve_session_path(args)
    session = load_session(path)
    if args.unverified:
        items = [x.strip() for x in args.unverified.split(";")]
        session["unverified_items"] = items
        
    report = ReportGenerator.generate_markdown_report(session)
    session["state"] = "FINISHED"
    save_session(session, path)

    vault_root = str(Path(__file__).resolve().parents[2])

    # 02.12 full audit F-T (the root-cause half): the dev wave is the
    # EXPLICIT ACT that keeps the SSoT code-line index fresh. The
    # index contract (code_line_index.py) keeps verify RED-on-purpose
    # (no auto-heal on the verify path); what was missing is the
    # lifecycle hook — waves that touched >300-line modules closed
    # GREEN on app-local evidence while the index rotted, quick_verify
    # phase 12 went RED daily, and the 2-attempt breaker pushed the
    # daily guard into BACKOFF (02.12: 3 consecutive failures).
    # Finishing now reconciles the index with the live code.
    index_note = _reconcile_code_line_index(vault_root)
    
    # Rule #71 (24.11 R15): the report must stay inside and_os/var/ and is
    # written atomically (the old CWD-relative default planted DEV_REPORT.md
    # at the vault root - incident report: and_os/var/audits/DEV_REPORT_R14_2411.md)
    report_file = resolve_report_path(args.report_file, session["session_id"],
                                      vault_root)
    if not vault_safe_write(report_file, report, validate=False):
        print(json.dumps({"status": "ERROR", "state": "FINISHED",
                          "error": f"report write failed: {report_file}"}))
        sys.exit(1)

    print(json.dumps({
        "status": "OK",
        "state": "FINISHED",
        "report_file": report_file,
        "code_line_index": index_note
    }))


def _reconcile_code_line_index(vault_root: str) -> dict:
    """The F-T finish hook: verify (then rebuild if stale) the SSoT
    code-line index so a finished wave leaves the index consistent
    with the live code.

    Deliberate semantics: the hook never blocks the finish (the
    session state is already persisted and the report is the primary
    artifact) — a hook failure is surfaced in the finish output and
    in the index_note, never as a crash. The verify path itself
    (quick_verify phase 12, code_line_index.py verify) stays
    RED-on-purpose for drift that appears OUTSIDE a dev wave.
    """
    import importlib.util
    note = {"status": "unknown"}
    try:
        script = os.path.join(vault_root, "and_os", "bin",
                              "code_line_index.py")
        spec = importlib.util.spec_from_file_location(
            "code_line_index_finish_hook", script)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        index_path = os.path.join(vault_root, cli.INDEX_REL)
        ok, msg = cli.verify_freshness(vault_root, index_path)
        if ok:
            note = {"status": "fresh", "detail": msg}
            return note
        # stale (or missing) -> the explicit rebuild
        cli.build_index(vault_root, index_path)
        ok2, msg2 = cli.verify_freshness(vault_root, index_path)
        if ok2:
            note = {"status": "rebuilt", "detail": msg2,
                    "stale_reason": msg}
        else:
            note = {"status": "rebuild_failed", "detail": msg2,
                    "stale_reason": msg}
    except (OSError, ValueError, SyntaxError) as err:
        note = {"status": "hook_error",
                "detail": f"{err.__class__.__name__}: {err}"}
    return note


def cmd_status(args):
    path = resolve_session_path(args)
    session = load_session(path)
    print(json.dumps(session, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="AnD os Modular Dev Flow Engine")
    subparsers = parser.add_subparsers(dest="command")

    p_init = subparsers.add_parser("init")
    p_init.add_argument("--task", required=True, help="Title/description of the task")

    p_spec = subparsers.add_parser("lock-spec")
    p_spec.add_argument("--goal", required=True, help="Strict objective of the task")
    p_spec.add_argument("--forbidden", required=True, help="Forbidden actions / sensitive systems (semicolon separated)")
    p_spec.add_argument("--acceptance", required=True, help="Exact acceptance criteria (DoD)")

    p_plan = subparsers.add_parser("plan")
    p_plan.add_argument("--file", required=True, help="Path to JSON file containing DAG steps")

    p_begin = subparsers.add_parser("step-begin")
    p_begin.add_argument("--id", required=True, help="Step ID to begin")

    p_verify = subparsers.add_parser("step-verify")
    p_verify.add_argument("--cmd", required=False, help="Custom verification command (optional, defaults to step.verify_cmd)")
    p_verify.add_argument("--timeout", type=int, required=False,
                          help="Verify command timeout in seconds (defaults to step.verify_timeout or 120)")
    p_verify.add_argument("--new-hypothesis", dest="new_hypothesis", required=False,
                          help="Rule #75: an explicitly different strategy after 2 failed "
                               "attempts; unblocks the step and resets the attempt counter "
                               "(recorded on the step for audit)")

    p_finish_step = subparsers.add_parser("step-finish")

    p_rollback = subparsers.add_parser("rollback")

    p_finish = subparsers.add_parser("finish")
    p_finish.add_argument("--unverified", required=False, help="Semicolon separated list of unverified physical items")
    p_finish.add_argument("--report-file", required=False, default=None,
                          help="Report destination. Must stay inside "
                               "and_os/var/ (Rule #71). Default: "
                               "and_os/var/audits/DEV_REPORT_<session_id>.md")

    p_status = subparsers.add_parser("status")

    # R17 per-session mode: every subcommand accepts --session <id|path>.
    for sp in (p_init, p_spec, p_plan, p_begin, p_verify, p_finish_step,
               p_rollback, p_finish, p_status):
        sp.add_argument("--session", required=False,
                        help="Session id (from the init output) or full path "
                             "to the session file (R17 per-session state)")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    cmds = {
        "init": cmd_init,
        "lock-spec": cmd_lock_spec,
        "plan": cmd_plan,
        "step-begin": cmd_step_begin,
        "step-verify": cmd_step_verify,
        "step-finish": cmd_step_finish,
        "rollback": cmd_rollback,
        "finish": cmd_finish,
        "status": cmd_status
    }
    cmds[args.command](args)


if __name__ == "__main__":
    main()
