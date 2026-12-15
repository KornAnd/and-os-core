"""Base class and common execution context for modular CLI subsystems.
Follows UNIX / Git-style subcommand architecture.
"""

import os
import shutil
import sys
import subprocess
import json
import time
from typing import List, Dict, Any, Optional

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
AI_SCRIPT_DIR = os.path.join(VAULT_ROOT, "and_os", "bin")


def run_script(script_name: str, args: List[str] = None, no_bytecode: bool = False) -> Dict[str, Any]:
    """Execute a companion subsystem script in a deterministic sub-process."""
    if args is None:
        args = []
    search_paths = [
        AI_SCRIPT_DIR,
        os.path.abspath(os.path.join(AI_SCRIPT_DIR, "../boot")),
        os.path.abspath(os.path.join(AI_SCRIPT_DIR, "../sbin")),
        os.path.abspath(os.path.join(VAULT_ROOT, "and_os/lib/health")),
    ]
    script_path = None
    for sp in search_paths:
        candidate = os.path.join(sp, script_name)
        if os.path.exists(candidate):
            script_path = candidate
            break

    if not script_path:
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": f"Error: Script {script_name} not found across and_os/ (bin, sbin, boot)\n"
        }

    env = os.environ.copy()
    if no_bytecode:
        env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = f"{VAULT_ROOT}:{env.get('PYTHONPATH', '')}"

    cmd = [sys.executable, script_path] + args
    res = subprocess.run(cmd, capture_output=True, text=True, env=env)
    return {
        "returncode": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr
    }


def auto_log_telemetry(task: str, mode: str = "SYSTEM", skill: str = "sys_cli", result: str = "unrecorded") -> None:
    """Log task execution telemetry complying with Rule #11.

    result default 'unrecorded' (Stage-2 telemetry-honesty fix, 12.12): the
    old 'success' default was a legacy alias that normalised to 'new' — an
    optimistic assumption on AUTO invoke rows that never assess knowledge
    new/reused. 'unrecorded' is the honest state for an auto-log; a caller
    that DOES assess may pass new/reused explicitly.
    """
    telemetry_script = os.path.join(AI_SCRIPT_DIR, "telemetry_logger.py")
    if os.path.exists(telemetry_script):
        cmd = [
            sys.executable, telemetry_script,
            "--task", task,
            "--mode", mode,
            "--skill", skill,
            "--ctx", "min",
            "--result", result,
            # 03.12 F-R root-cause repair (W-FR-METRICS-0312): CLI invocations
            # are auto events, never task rows. Without --kind the logger's
            # CLI default ("task", the 29.11 journal contract) marked every
            # auto row as a task row, making the auto noise invisible to
            # kind-based filtering (live journal 03.12: 489/489 task,
            # 0 invoke). skill_metrics.py keeps the facade overlay
            # (sys.*/mcp.*) as the second line of defense for legacy rows.
            "--kind", "invoke",
        ]
        subprocess.run(cmd, capture_output=True, text=True)


def _await_service_settle(state_path: str, svc_id: str, timeout: float,
                          trigger_time_str: str):
    """Closed-loop wait for a manual service run (13.11, no LLM in the middle).

    Polls the supervisor state mesh (written on the 30s state cadence —
    supervisor_paths.STATE_WRITE_INTERVAL_SEC; the old "~2s" docstring was
    stale since 17.11, audit A-F19)
    until the service settles: a state STRICTLY NEWER than the trigger
    moment (second-granularity, lexicographic = chronological for the
    fixed format) shows the id with the pid released and an idle status.
    Returns the final service info dict, or None on timeout.

    S-12-audit (26.11, core audit s3): moved from sys_services.py to base
    (SSoT) so the canonical daemon handler in cmd_hub can share it without
    a cmd_hub -> sys_services import cycle.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with open(state_path, encoding="utf-8") as handle:
                mesh = json.load(handle)
        except (OSError, ValueError):
            mesh = {}
        mesh_ts = mesh.get("timestamp", "")
        svc = (mesh.get("services") or {}).get(svc_id)
        if svc is not None and mesh_ts > trigger_time_str:
            # A-F19 (audit 13.14): BACKOFF/FAILED are settled terminal
            # states with the pid released — waiting for them until the
            # full timeout hung the CLI on a breaker-state service.
            idle = svc.get("status") in ("ON_DEMAND", "SCHEDULED",
                                         "DISABLED", "BACKOFF", "FAILED")
            if idle and svc.get("pid") is None:
                return svc
        time.sleep(1.0)
    return None


def _require_binary(name: str) -> str:
    """S-13 (26.11): resolve an external binary or fail loud.

    A missing binary is an environment defect, not a crash: the operator
    gets an actionable stderr line and the shell's command-not-found code
    (127) instead of a FileNotFoundError traceback from deep in a handler
    (25.11 deep audit: raw uv/launchctl/open calls on a clean macOS).

    S-12 (26.11): lives here (SSoT) — consumed by the monolith and by
    cli_subsystems/cmd_hub.py alike.
    """
    path = shutil.which(name)
    if not path:
        sys.stderr.write(
            f"[sys_cli] external binary not found: {name} — "
            f"the command cannot run without it (toolchain SSoT: "
            f"and_os/etc/toolchain.lock.json)\n")
        sys.exit(127)
    return path


class BaseSubsystem:
    """Abstract base class for domain CLI subsystems."""
    name: str = "base"
    description: str = "Base subsystem"

    @classmethod
    def register_subparsers(cls, subparsers) -> None:
        """Register domain-specific argument subparser."""
        raise NotImplementedError

    @classmethod
    def execute(cls, args: Any) -> int:
        """Execute the command and return exit code."""
        raise NotImplementedError
