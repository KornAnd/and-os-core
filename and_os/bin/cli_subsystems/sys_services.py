"""System Services, Daemons, and Domain Bridges Subsystem.
Modular extraction from sys_cli.py following Clean Architecture (Uncle Bob).
Handles daemon, islands, finance, health, telemetry_sync, tasks, skills, skill, event, project, vfs, app, backup, toolchain, sync, state, chunk, taskdb, init, preflight.
"""

import os
import sys
import json
import socket
import subprocess
import time
from typing import Any
from and_os.bin.cli_subsystems.base import (BaseSubsystem, run_script, auto_log_telemetry,
                                            VAULT_ROOT, AI_SCRIPT_DIR,
                                            _await_service_settle)


class ServicesSubsystem(BaseSubsystem):
    name = "services"
    description = "LaunchAgents daemons, islands registry, domain bridges, health, finance, and background sync"

    @classmethod
    def register_subparsers(cls, subparsers) -> None:
        import argparse

        # daemon
        p_daemon = subparsers.add_parser("daemon", help="The control of the macOS background daemons and the Pulsar services (Rule #28)")
        p_daemon.add_argument("action", choices=["status", "restart", "start", "stop", "trigger"], help="The action over the daemons (start/stop = the on-demand residents, trigger = a closed manual run of an on-demand cron service)")
        p_daemon.add_argument("pos_target", nargs="?", default="", help="The service name (the positional argument)")
        p_daemon.add_argument("--target", type=str, default="", help="The service name (the flag)")
        p_daemon.add_argument("--timeout", type=float, default=600.0, help="The max wait for a trigger run to settle, in seconds (default 600)")

        # islands
        p_islands = subparsers.add_parser("islands", help="The summary of the 9 logical islands and the detailed passport (--info <1-9>)")
        p_islands.add_argument("--info", type=int, choices=range(1, 10), help="The island number (1-9)")

        # telemetry_sync
        p_telemetry_sync = subparsers.add_parser("telemetry_sync", help="The weekly deep analysis and the synchronization of the telemetry_sync Connect biometrics")
        p_telemetry_sync.add_argument("--mock", action="store_true", help="Use the verified profile dataset")
        p_telemetry_sync.add_argument("--json", action="store_true", help="The output in the JSON format")

        # health
        p_health = subparsers.add_parser("health", help="The unified cross synthesis of the health contour")
        p_health.add_argument("--patient", choices=["operator", "the patient", "yulia", "pavel", "mom"], help="The patient ID")
        p_health.add_argument("--summary", action="store_true", help="The compressed report over the patient")
        p_health.add_argument("--check", action="store_true", help="The integrity check of the base")
        p_health.add_argument("--json", action="store_true", help="The output in the JSON format")

        # finance
        p_fin = subparsers.add_parser("finance", help="The slice of the investment capital")
        p_fin.add_argument("--broker", choices=["broker_account", "alfa"], help="The filter by the broker")
        p_fin.add_argument("--summary", action="store_true", help="The compressed Net Worth summary")
        p_fin.add_argument("--check", action="store_true", help="The integrity check of the base")
        p_fin.add_argument("--json", action="store_true", help="The output in the JSON format")

        # tasks
        p_tasks = subparsers.add_parser("tasks", help="The instant production pulse of the studio and the operational control of the tasks")
        p_tasks.add_argument("--pulse", action="store_true", help="The compressed operational pulse")
        p_tasks.add_argument("--project", choices=["mars", "kot", "pm", "Studio"], help="The filter by the project")
        p_tasks.add_argument("--complete", default="", help="Mark the task as completed")
        p_tasks.add_argument("--check", action="store_true", help="The check of the SQLite tasks base")
        p_tasks.add_argument("--json", action="store_true", help="The output in the JSON format")

        # vfs
        p_vfs = subparsers.add_parser("vfs", help="The reactive virtual file system")
        p_vfs.add_argument("--status", action="store_true", help="The VFS status and the background daemon")
        p_vfs.add_argument("--pulsar", action="store_true", help="The matrix of the Pulsar Space services")
        p_vfs.add_argument("--find", type=str, help="The files search by the SQLite index")
        p_vfs.add_argument("--island", type=str, help="The filter by the island (1-9)")
        p_vfs.add_argument("--ext", type=str, help="The filter by the file extension")
        p_vfs.add_argument("--sync", action="store_true", help="The VFS index synchronization")
        p_vfs.add_argument("--start", action="store_true", help="The launch of the VFS background daemon")
        p_vfs.add_argument("--stop", action="store_true", help="The stop of the VFS background daemon")

        # event
        p_evt = subparsers.add_parser("event", help="The event bus of the AnD os")
        p_evt.add_argument("action", choices=["emit", "list", "clear"], help="The action over the event bus")
        p_evt.add_argument("type", nargs="?", default="EVENT", help="The event type")
        p_evt.add_argument("payload", nargs="?", default="{}", help="The payload")
        p_evt.add_argument("--source", default="cli", help="The event source")
        p_evt.add_argument("-n", "--count", type=int, default=20, help="The count of the events")
        p_evt.add_argument("--json", action="store_true", help="The output in the JSON")

        # project
        p_proj = subparsers.add_parser("project", help="The control of the projects registry (Pulsar / Xcode)")
        p_proj.add_argument("subaction", nargs="?", choices=["list", "pulsar", "xcode"], default="list")
        p_proj.add_argument("--scan", action="store_true", help="Scan the applications")
        p_proj.add_argument("--sync", action="store_true", help="Synchronize the passports")
        p_proj.add_argument("--name", help="The name of the service or the game")
        p_proj.add_argument("--desc", help="The description of the project")
        p_proj.add_argument("--category", default="Web Dashboard")
        p_proj.add_argument("--type", default="iOS Game / SpriteKit")
        p_proj.add_argument("--port", type=int, help="The network TCP port")
        p_proj.add_argument("--status", choices=["production", "active", "in_development", "concept"], default="active")
        p_proj.add_argument("--repo", help="The path to the sources")
        p_proj.add_argument("--source", help="The path to the Xcode sources")
        p_proj.add_argument("--tags", help="The tags separated by a comma")

        # app
        p_app = subparsers.add_parser("app", help="The control of the link with the external web applications")
        p_app.add_argument("--blueprint", type=str, help="Generate the architectural prompt-passport")

        # backup
        p_bup = subparsers.add_parser("backup", help="The full backup of the Obsidian Vault storage")
        p_bup.add_argument("--status", action="store_true", help="Check the status of the last backup")

        # toolchain
        p_tc = subparsers.add_parser("toolchain", help="The control and the conformity check of the toolchain (Rule #68)")
        p_tc.add_argument("action", choices=["status", "check", "sync"], default="status", nargs="?")

        # skills
        p_skills = subparsers.add_parser("skills", help="The parallel multithreaded audit and the control of the skills stack (SOS)")
        p_skills.add_argument("--probe", action="store_true", help="Launch the canary self-checks")
        p_skills.add_argument("--dormancy", action="store_true", help="The revision of the skills inactivity")
        p_skills.add_argument("--search", type=str, help="The search of the external agent skills")
        p_skills.add_argument("--inspect", type=str, help="The inspection of the external skill")
        p_skills.add_argument("--json", action="store_true", help="The output in the JSON")

        # export-skills
        p_exp = subparsers.add_parser("export-skills", help="The Zero-Leak standalone skills export for external harnesses (Rule #57/#58)")

        # skill
        p_skill = subparsers.add_parser("skill", help="The unified microkernel gateway to the skill modules")
        p_skill.add_argument("skill_action", choices=["run", "ref", "info", "pipe", "list", "lint", "verify"])
        p_skill.add_argument("skill_name", nargs="?")
        p_skill.add_argument("consumer", nargs="?")
        p_skill.add_argument("--topic")
        p_skill.add_argument("--list", action="store_true")
        p_skill.add_argument("--json", action="store_true")
        p_skill.add_argument("extra_args", nargs=argparse.REMAINDER)

    @classmethod
    def execute(cls, args: Any) -> int:
        cmd = args.command

        if cmd == "telemetry_sync":
            flags = []
            if getattr(args, "mock", False):
                flags.append("--mock")
            if getattr(args, "json", False):
                flags.append("--json")
            res = run_script("telemetry_sync_deep_sync.py", flags)
            print(res.get("stdout", ""), end="")
            if res.get("stderr"):
                print(res["stderr"], file=sys.stderr)
            auto_log_telemetry("telemetry_sync weekly deep sync", skill="sys.telemetry_sync")
            return res.get("returncode", 0)

        elif cmd == "health":
            flags = []
            if getattr(args, "check", False):
                res = run_script("health_bridge.py", ["check"])
            elif getattr(args, "summary", False) or getattr(args, "patient", None):
                pid = getattr(args, "patient", None) or "operator"
                bridge_flags = ["summary", "--patient", pid]
                if getattr(args, "json", False):
                    bridge_flags.append("--json")
                res = run_script("health_bridge.py", bridge_flags)
            else:
                if getattr(args, "json", False):
                    flags.append("--json")
                res = run_script("health_orchestrator_engine.py", flags)
            print(res.get("stdout", ""), end="")
            if res.get("stderr"):
                print(res["stderr"], file=sys.stderr)
            auto_log_telemetry("Health command execution", skill="sys.health")
            return res.get("returncode", 0)

        elif cmd == "finance":
            flags = []
            if getattr(args, "check", False):
                flags.append("check")
            else:
                flags.append("summary")
                if getattr(args, "broker", None):
                    flags.extend(["--broker", args.broker])
                if getattr(args, "json", False):
                    flags.append("--json")
            res = run_script("finance_bridge.py", flags)
            print(res.get("stdout", ""), end="")
            if res.get("stderr"):
                print(res["stderr"], file=sys.stderr)
            auto_log_telemetry("Finance summary check", skill="sys.finance")
            return res.get("returncode", 0)

        elif cmd == "tasks":
            flags = []
            if getattr(args, "check", False):
                flags.append("check")
            elif getattr(args, "complete", ""):
                flags.extend(["complete", args.complete])
                if getattr(args, "project", None):
                    flags.extend(["--project", args.project])
            else:
                flags.append("pulse")
                if getattr(args, "project", None):
                    flags.extend(["--project", args.project])
                if getattr(args, "json", False):
                    flags.append("--json")
            res = run_script("tasks_bridge.py", flags)
            print(res.get("stdout", ""), end="")
            if res.get("stderr"):
                print(res["stderr"], file=sys.stderr)
            auto_log_telemetry(f"Tasks pulse check ({getattr(args, 'project', 'all')})", skill="sys.tasks")
            return res.get("returncode", 0)

        elif cmd == "vfs":
            flags = []
            if getattr(args, "status", False):
                flags.append("--status")
            elif getattr(args, "pulsar", False):
                flags.append("--pulsar")
            elif getattr(args, "find", None):
                flags.extend(["--find", args.find])
                if getattr(args, "island", None):
                    flags.extend(["--island", args.island])
                if getattr(args, "ext", None):
                    flags.extend(["--ext", args.ext])
            elif getattr(args, "sync", False):
                flags.append("--sync")
            elif getattr(args, "start", False):
                flags.append("--start")
            elif getattr(args, "stop", False):
                flags.append("--stop")
            else:
                flags.append("--status")
            res = run_script("vfs_bridge.py", flags)
            print(res.get("stdout", ""), end="")
            if res.get("stderr"):
                print(res["stderr"], file=sys.stderr)
            auto_log_telemetry("VFS command execution", skill="sys.vfs")
            return res.get("returncode", 0)

        elif cmd == "daemon":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_daemon  # S-12-audit (26.11, core audit s3): the single canonical daemon handler
            return cmd_daemon(args)
        elif cmd == "islands":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_islands  # S-12 (26.11): handlers on the subsystem side
            cmd_islands(args)
            return 0

        elif cmd == "skills":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_skills  # S-12 (26.11): handlers on the subsystem side
            cmd_skills(args)
            return 0

        elif cmd == "export-skills":
            script = os.path.join(AI_SCRIPT_DIR, "export_skills.py")
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            res = subprocess.run([sys.executable, script], env=env)
            auto_log_telemetry("Zero-Leak skills export", skill="sys.export_skills")
            return res.returncode

        elif cmd == "skill":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_skill  # S-12 (26.11): handlers on the subsystem side
            cmd_skill(args)
            return 0

        elif cmd == "event":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_event  # S-12 (26.11): handlers on the subsystem side
            return cmd_event(args)

        elif cmd == "project":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_project  # S-12 (26.11): handlers on the subsystem side
            cmd_project(args)
            return 0

        elif cmd == "app":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_app  # S-12 (26.11): handlers on the subsystem side
            cmd_app(args)
            return 0

        elif cmd == "backup":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_backup  # S-12 (26.11): handlers on the subsystem side
            return cmd_backup(args)

        elif cmd == "toolchain":
            from and_os.bin.cli_subsystems.cmd_hub import cmd_toolchain  # S-12 (26.11): handlers on the subsystem side
            cmd_toolchain(args)
            return 0

        return 1
