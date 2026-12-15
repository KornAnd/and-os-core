#!/usr/bin/env python3
"""
sys_cli.py — Unified Modular Dispatcher of AnD os (Modular Core CLI).
Consolidates all system scripts and core modules into a single CLI with telemetry and IPC:
  - sys_cli.py audit [--compact] [--fix]
  - sys_cli.py sync [--fix] [--path PATH]
  - sys_cli.py state [--get DOMAIN | --get-all | --sync-auto | --set DOMAIN --key KEY --val VAL]
  - sys_cli.py vacuum [--all | --vault | --pulsar] [--dry-run]
  - sys_cli.py skills [--probe] [--dormancy] [--json]
  - sys_cli.py daemon [status | restart]

Core Invariants: Think in Code (Rule #16), IPC Data Bus, Hermetic FHS, Auto-Telemetry.
"""

import sys  # R-10: must precede every and_os import (bytecode-leak guard below)

# R-10 (21.11, F-6 recurrences #5/#6): bytecode-leak guard. A foreign
# interpreter (e.g. a bare Homebrew python3.15) reaching the kernel before
# the Rule #68 re-exec writes non-golden pyc files into the vault and
# red-lines Ring 0 / quick_verify / the release gate. sys.dont_write_bytecode
# is consulted per-import, so sealing it here - before any and_os import -
# covers the whole process regardless of launcher; the stderr notice keeps
# the caller informed about the interpreter skew.
sys.dont_write_bytecode = True
if sys.version_info[:2] != (3, 12):
    sys.stderr.write(
        "[sys_cli] WARNING (R-10): launched under Python %d.%d, golden toolchain is "
        "3.12 (and_os/.venv). Bytecode writes disabled for this process; "
        "Rule #68 re-exec follows under the canonical venv.\n"
        % (sys.version_info[0], sys.version_info[1]))

import os
import json
import time
import shutil
import socket
import argparse
import pathlib  # S-16 (25.11): ToolchainManager gets the real vault root
import subprocess
from concurrent.futures import ThreadPoolExecutor  # S-03 (25.11): sync --parallel
from datetime import datetime
from typing import Dict, Any, Optional, List

AI_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.getenv("AND_VAULT_ROOT") or os.getenv("AND_ROOT") or os.path.abspath(os.path.join(AI_SCRIPT_DIR, "../.."))
if VAULT_ROOT not in sys.path:
    sys.path.insert(0, VAULT_ROOT)
PULSAR_ROOT = os.getenv("PULSAR_ROOT", os.path.expanduser("./pulsar"))
# S-09 (25.11): home paths are module constants — the 25.11 audit found six
# inline os.path.expanduser("~/.<app>") calls scattered across the kernel.
XCODE_ROOT = os.getenv("XCODE_ROOT", os.path.expanduser("./xcode"))
LAUNCH_AGENTS_DIR = os.path.expanduser("~/Library/LaunchAgents")
GEMINI_CONFIG_DIR = os.path.expanduser("~/.gemini/config")
GEMINI_ANTIGRAVITY_DIR = os.path.join(os.path.dirname(GEMINI_CONFIG_DIR), "antigravity")
OPENCODE_GLOBAL_CONFIG = os.path.expanduser("~/.config/opencode/opencode.json")
OPENCODE_HOME_CONFIG = os.path.expanduser("~/.opencode/opencode.json")
SUPERVISOR_PLIST = "com.and_os.core_supervisor"

# Rule #68: Toolchain & Environment Parity Invariant (Auto-reexec under canonical .venv)
try:
    from and_os.lib.core.toolchain import ToolchainManager
    ToolchainManager(pathlib.Path(VAULT_ROOT)).ensure_canonical_python(auto_reexec=True)
except (ImportError, AttributeError, OSError) as err:
    sys.stderr.write(f"[sys_cli] Notice: toolchain auto-reexec skipped ({err})\n")

# S-12 (26.11): run_script / auto_log_telemetry / _require_binary are
# defined exactly once in cli_subsystems/base.py (SSoT: deterministic
# PYTHONPATH env for every child) and consumed by both dispatch paths —
# the 25.11 dual definition (search-path and env divergence) is retired.
from and_os.bin.cli_subsystems.base import (  # noqa: E402  (S-12 SSoT)
    _require_binary,
    auto_log_telemetry,
    run_script,
)
# Ring 2.6 long-file cap (13.12 release wave): the permission-probe cluster
# moved to sys_cli_gates.py; re-exported here so consumers and tests keep
# the historical import path (sys_cli.oc_permission_table_edit_bypass).
from and_os.bin.sys_cli_gates import (  # noqa: E402  (F401: re-export)
    oc_permission_table_edit_bypass,
)

def run_child(script_name: str, args_list: list, telemetry_task: str = None,
              telemetry_skill: str = "sys_cli", **script_kwargs) -> int:
    """S-05 (26.11): the single child-runner for the monolithic dispatch.

    25.11 deep audit (S-05, P2): inline main() branches dropped the child
    return code on ~16 commands (they exited 0 on failure) while the fast
    path propagated it — the same command exited 0 or N depending on which
    path ran. run_child() is the unified contract: print both channels,
    fire telemetry only when a task name is given, and RETURN the child rc
    — the branch must sys.exit() with it. Both dispatch paths now observe
    identical exit codes by construction.
    """
    res = run_script(script_name, args_list, **script_kwargs)
    print(res.get("stdout", ""), end="")
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    if telemetry_task:
        auto_log_telemetry(telemetry_task, skill=telemetry_skill)
    return res.get("returncode", 0)

def _quarantine_for_removal(path: str) -> None:
    """M-1 (13.12 kernel audit, Rule #53): NO physical delete.

    sync_global_rules runs on EXTERNAL mirrors (Gemini/Pulsar dirs), and
    the vault trash channel (`sys_cli trash`) is vault-contained (S-11) —
    it would refuse these paths. So quarantine LOCALLY: rename into a
    `.trash/` folder next to the file. The content survives (restore
    possible); os.remove never runs on user-visible files here."""
    parent = os.path.dirname(path)
    base = os.path.basename(path)
    trash_dir = os.path.join(parent, ".trash")
    os.makedirs(trash_dir, exist_ok=True)
    dst = os.path.join(trash_dir, base)
    if os.path.exists(dst):
        # no silent overwrite — timestamp the collision (mirrors the
        # vault trash's loud-refusal posture, but non-interactive: sync
        # is automated).
        stem, ext = os.path.splitext(base)
        dst = os.path.join(trash_dir, f"{stem}.{int(time.time())}{ext}")
    shutil.move(path, dst)

def sync_global_rules() -> None:
    """Сквозная синхронизация канонических правил Obsidian Vault с глобальным окружением Antigravity и Pulsar."""
    sources = {
        "AGENTS.md": os.path.join(VAULT_ROOT, "AGENTS.md"),
        "GEMINI.md": os.path.join(VAULT_ROOT, "AGENTS.md"),
        "CORE_RULES_MINI.md": os.path.join(VAULT_ROOT, "and_os", "etc", "CORE_RULES_MINI.md"),
        "DEV_PROTOCOL.md": os.path.join(VAULT_ROOT, "and_os", "etc", "DEV_PROTOCOL.md")
    }
    targets = [
        GEMINI_CONFIG_DIR,
        GEMINI_ANTIGRAVITY_DIR,
        os.path.join(PULSAR_ROOT, "docs"),
        os.path.join(PULSAR_ROOT, "mc_doc")
    ]
    # Auto-cleanup stray symlinks from pulsar root if created by mistake
    pulsar_root = PULSAR_ROOT
    for stray_name in sources.keys():
        stray_path = os.path.join(pulsar_root, stray_name)
        if os.path.islink(stray_path):
            try:
                # M-1 (Rule #53): quarantine, never physically delete.
                _quarantine_for_removal(stray_path)
            except OSError as err:
                sys.stderr.write(f"[sys_cli:sync_rules] Warning: failed to quarantine stray symlink {stray_path}: {err}\n")

    synced = 0
    for target_dir in targets:
        if os.path.exists(target_dir):
            for name, src in sources.items():
                if os.path.exists(src):
                    dest = os.path.join(target_dir, name)
                    try:
                        if not os.path.exists(dest) or not os.path.islink(dest) or os.path.realpath(dest) != os.path.realpath(src):
                            if os.path.islink(dest) or os.path.exists(dest):
                                # M-1 (Rule #53): the old dest may be a REGULAR
                                # file (not a symlink) — os.remove destroyed it
                                # physically, every sync, no recovery. Quarantine.
                                _quarantine_for_removal(dest)
                            os.symlink(src, dest)
                            synced += 1
                    except OSError as err:
                        sys.stderr.write(f"[sys_cli:sync_rules] Warning: failed to link {dest} -> {src}: {err}\n")
    print("⚡ Сквозная синхронизация глобальных правил (Antigravity & Pulsar) активна.")

def print_agent_motd() -> None:
    """L1 Fast Agent Capsule / MOTD Banner (~80 tokens). Output once on init/preflight."""
    ver = "1.10.0"
    rel_summary = ""
    try:
        from and_os.lib.core.root_config import get_system_version
        v_full = get_system_version(VAULT_ROOT)
        ver = ".".join(v_full.split(".")[:2])
    except (ImportError, AttributeError, KeyError) as err:
        sys.stderr.write(f"[sys_cli:motd] Notice: using fallback version ({err})\n")

    try:
        from and_os.lib.core.release_ledger import get_compact_motd_summary
        rel_summary = get_compact_motd_summary()
    except (ImportError, AttributeError, KeyError) as err:
        sys.stderr.write(f"[sys_cli:motd] Notice: release summary skipped ({err})\n")

    mode_name = "DEV"
    try:
        from and_os.bin.context_mode_manager import ContextModeManager
        mode_name = ContextModeManager(VAULT_ROOT).get_current_mode().upper()
    except (ImportError, AttributeError, OSError) as err:
        sys.stderr.write(f"[sys_cli:motd] Notice: mode manager skipped ({err})\n")

    print("=" * 65)
    print(f"🌌 AnD os v{ver} | AGENT FAST CAPSULE (MOTD / Ring 1) | MODE: {mode_name}")
    if rel_summary:
        print(f"📦 RELEASE: {rel_summary}")
    print("🚨 INVARIANTS: Чат/отчёты strictly Russian | Diff <= 15 строк | No bare except")
    print("📁 SCOPE: Знания -> Nero/<тема>/ (ЗАПРЕТ Nero/ai/docs/) | Код -> and_os/")
    print("🛑 PROTOCOL: Stop-on-3 Rule | Anti-Beta-Tester Gate | RED ZONE: No OS input hooks/resets")
    print("🛰️ PROCFS BEACON (0-Token): python3 and_os/bin/sys_cli.py proc --cat <sys|health|pulsar>")
    # Rule #68: Toolchain parity banner
    try:
        from and_os.lib.core.toolchain import ToolchainManager
        tc_res = ToolchainManager().check_parity()
        tc_icon = "🟢" if tc_res["passed"] else "🔴"
        tc_py = tc_res["stack"].get("python", {}).get("active", "unknown")
        # 26.11 (core audit s6): render the live golden stack, not a
        # hardcoded major-version placeholder (drifted on every upgrade).
        tc_bun = str(tc_res["stack"].get("bun", {}).get("version", "?"))
        tc_swift_parts = str(tc_res["stack"].get("swift", {}).get("version", "")).split()
        tc_swift = tc_swift_parts[3] if len(tc_swift_parts) > 3 else "?"
        tc_ff = "OK" if tc_res["stack"].get("ffmpeg", {}).get("passed") else "FAIL"
        print(f"⚙️ TOOLCHAIN: {tc_icon} Python {tc_py} (Target: 3.12.11) | "
              f"Bun {tc_bun} | Swift {tc_swift} | FFmpeg {tc_ff}")
    except (ImportError, AttributeError, KeyError) as err:
        sys.stderr.write(f"[sys_cli:motd] Notice: toolchain check skipped ({err})\n")
    print("🏁 DoD: sys_cli verify PASS (Rule #65) + audit PASS + блок 'НЕ ПРОВЕРЕНО'")
    print("=" * 65)

def cmd_audit(args: Any) -> None:
    from and_os.bin.cli_subsystems import get_subsystem
    sub = get_subsystem("audit")
    ret = sub.execute(args) if sub else 1
    if ret != 0:
        sys.exit(ret)

def cmd_sync(args: Any) -> int:
    flags = ["--fix"] if args.fix else ["--check"]
    if args.path:
        flags.extend(["--path", args.path])
    res = run_script("sync_context.py", flags)
    print(res["stdout"])
    if res["stderr"]:
        print(res["stderr"], file=sys.stderr)
    # S-05a (26.11): the command rc is the worst child rc — a failed
    # component must not masquerade as a completed sync.
    rc = res.get("returncode", 0)

    # M-2 (13.12 kernel audit): `sync` WITHOUT --fix was a LIE — only
    # sync_context received --check, while state/taskdb/blueprint/
    # toolchain/global-rules were MUTATED anyway (a "diagnostic" run
    # with write side effects). Diagnostic mode is now truly read-only:
    # every mutation phase runs ONLY under --fix.
    if not args.fix:
        print("🔍 Diagnostic mode (no --fix): context check only — state/"
              "taskdb/blueprint/toolchain/global-rules mutations SKIPPED.")
        auto_log_telemetry("Sync context (check, read-only per M-2)", skill="sys.sync")
        return rc

    if getattr(args, "parallel", False):
        print("🚀 Запуск параллельной синхронизации фоновых компонентов (ThreadPoolExecutor)...")
        tasks = [
            ("state_manager.py", ["--sync-auto"], "⚡ Авто-экстракция состояний доменов"),
            ("task_db_engine.py", [], "⚡ Индексация задач в SQLite"),
            ("obsidian_blueprint_generator.py", [], "⚡ Обновление Obsidian Blueprint"),
            ("system_tools_map.py", ["--build"], "⚡ Синхронизация SYSTEM_TOOLCHAIN")
        ]
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(run_script, s, f) for s, f, label in tasks]
            for i, fut in enumerate(futures):
                res_i = fut.result()
                label = tasks[i][2]
                rc_i = res_i.get("returncode", 0)
                if rc_i != 0:
                    rc = rc if rc != 0 else rc_i
                    print(f"{label} завершена [FAIL rc={rc_i}].")
                    if res_i.get("stderr"):
                        print(res_i["stderr"], file=sys.stderr)
                else:
                    print(f"{label} завершена [OK].")
    else:
        # Auto sync domain states
        state_res = run_script("state_manager.py", ["--sync-auto"])
        rc = rc if rc != 0 else state_res.get("returncode", 0)
        if state_res.get("stderr"):
            print(state_res["stderr"], file=sys.stderr)
        print("⚡ Авто-экстракция состояний доменов завершена.")

        # Auto index tasks
        task_res = run_script("task_db_engine.py", [])
        rc = rc if rc != 0 else task_res.get("returncode", 0)
        if task_res.get("stderr"):
            print(task_res["stderr"], file=sys.stderr)
        print("⚡ Индексация задач в SQLite завершена.")

        # Auto check/update Obsidian Blueprint (once a month)
        bp_res = run_script("obsidian_blueprint_generator.py", [])
        rc = rc if rc != 0 else bp_res.get("returncode", 0)
        if bp_res.get("stdout"):
            print(f"⚡ {bp_res['stdout'].strip()}")

        # Auto update Toolchain and Runtime Environment map
        tc_res = run_script("system_tools_map.py", ["--build"])
        rc = rc if rc != 0 else tc_res.get("returncode", 0)
        print("⚡ Регламент версий рантаймов и библиотек (SYSTEM_TOOLCHAIN) синхронизирован.")

    # Auto sync global rules to ~/.gemini and Pulsar workspaces
    sync_global_rules()

    auto_log_telemetry(f"Sync context ({'fix' if args.fix else 'check'})", skill="sys.sync")
    return rc

def cmd_state(args: Any) -> int:
    flags = []
    if args.sync_auto:
        flags.append("--sync-auto")
    elif args.get:
        flags.extend(["--get", args.get])
    elif args.get_all:
        flags.append("--get-all")
    elif args.set and args.key and args.val:
        flags.extend(["--set", args.set, "--key", args.key, "--val", args.val])
    else:
        flags.append("--get-all")
    
    res = run_script("state_manager.py", flags)
    print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("State Manager query", skill="sys.state")
    return res.get("returncode", 0)

def cmd_chunk(args: Any) -> int:
    flags = ["--file", args.file]
    if args.act:
        flags.extend(["--act", str(args.act)])
    if args.episode:
        flags.extend(["--episode", str(args.episode)])
    if args.chapter:
        flags.extend(["--chapter", str(args.chapter)])
    
    res = run_script("script_chunker.py", flags)
    print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("Script Chunker query", skill="sys.chunker")
    return res.get("returncode", 0)

def cmd_taskdb(args: Any) -> int:
    flags = []
    if args.index:
        flags.append("--index")
    elif args.query:
        flags.append("--query-pending")
        if args.domain:
            flags.extend(["--domain", args.domain])
    elif args.canvas:
        flags.append("--build-canvas")
    else:
        flags.append("--index")
    
    res = run_script("task_db_engine.py", flags)
    print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("Task DB query/index", skill="sys.taskdb")
    return res.get("returncode", 0)

def cmd_deconstruct(args: Any) -> int:
    flags = [args.target]
    if getattr(args, "json", False):
        flags.append("--json")
    if getattr(args, "out", None):
        flags.extend(["--out", args.out])
    res = run_script("app_deconstructor.py", flags)
    if "stdout" in res:
        print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry(f"App deconstruction: {args.target}", skill="app-deconstructor")
    return res.get("returncode", 0)

def cmd_postmortem(args: Any) -> int:
    flags = [args.sprint]
    if getattr(args, "file", None):
        flags.extend(["--file", args.file])
    if getattr(args, "json", False):
        flags.append("--json")
    if getattr(args, "out", None):
        flags.extend(["--out", args.out])
    res = run_script("postmortem_analyzer.py", flags)
    if "stdout" in res:
        print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry(f"Production postmortem: {args.sprint}", skill="postmortem-analyzer")
    return res.get("returncode", 0)

def cmd_contract(args: Any) -> int:
    flags = [args.operation_id]
    if getattr(args, "desc", None):
        flags.extend(["--desc", args.desc])
    if getattr(args, "capabilities", None):
        flags.append("--capabilities")
        flags.extend(args.capabilities)
    if getattr(args, "params", None):
        flags.extend(["--params", args.params])
    if getattr(args, "returns", None):
        flags.extend(["--returns", args.returns])
    if getattr(args, "idempotent", False):
        flags.append("--idempotent")
    if getattr(args, "json", False):
        flags.append("--json")
    res = run_script("api_contract_generator.py", flags)
    if "stdout" in res:
        print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry(f"Contract generation: {args.operation_id}", skill="api-contract-generator")
    return res.get("returncode", 0)

def cmd_bible(args: Any) -> int:
    flags = [args.script_file]
    if getattr(args, "json", False):
        flags.append("--json")
    if getattr(args, "out", None):
        flags.extend(["--out", args.out])
    res = run_script("script_bible_extractor.py", flags)
    if "stdout" in res:
        print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry(f"Script bible extraction: {args.script_file}", skill="script-bible-extractor")
    return res.get("returncode", 0)

def cmd_preflight(args: Any) -> int:
    print_agent_motd()
    flags = []
    if getattr(args, "hours", None):
        flags.extend(["--hours", str(args.hours)])
    res = run_script("sync_preflight.py", flags)
    print(res["stdout"], end="")
    if res["stderr"]:
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("Pre-flight scan & delta sync", skill="sys.preflight")
    return res.get("returncode", 0)

def cmd_init(args: Any) -> int:
    print_agent_motd()
    # Rule №47: Pre-Flight Cross-Chat Delta Scan first
    pf_res = run_script("sync_preflight.py", [])
    if pf_res["stdout"]:
        print(pf_res["stdout"], end="")
    rc = pf_res.get("returncode", 0)
    # S-04 (25.11): --check-only used to be computed into a dead local and
    # dropped — the init always repaired. Forward the flag (sync_service.py
    # declares it) so `init --check-only` is diagnostics-only.
    sync_flags = ["--json"] if args.json else []
    if args.check_only:
        sync_flags.append("--check-only")
    res = run_script("sync_service.py", sync_flags)
    if "stdout" in res:
        print(res["stdout"])
    else:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("Init: preflight + service sync", skill="sys.init")
    return rc if rc != 0 else res.get("returncode", 0)

def cmd_daemon(args: Any) -> int:
    # S-12-audit (26.11, core audit s3): the monolith no longer carries a
    # second daemon implementation — the legacy copy truncated the
    # supervisor STATUS payload at recv(4096) and printed a stale
    # 2-service launchctl grid under a healthy supervisor. Both dispatch
    # modes now run the single canonical handler (cmd_hub).
    from and_os.bin.cli_subsystems.cmd_hub import cmd_daemon as _daemon_handler
    return _daemon_handler(args)

def cmd_top(args: Any) -> int:
    res = run_script("system_dashboard.py", [])
    print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("System TUI top dashboard", skill="sys.top")
    return res.get("returncode", 0)

def cmd_terminal(args: Any) -> int:
    term_dir = os.path.join(PULSAR_ROOT, "AND_Terminal")
    server_script = os.path.join(term_dir, "server.py")
    if not os.path.exists(server_script):
        # Fallback to in-vault location
        server_script = os.path.join(VAULT_ROOT, "and_os/opt/terminal/server.py")
        if not os.path.exists(server_script):
            print(f"[!] Файл {server_script} не найден.", file=sys.stderr)
            auto_log_telemetry("AND_Terminal Web Console launch FAILED (missing server)", skill="sys.terminal")
            return 1

    # M-X3 (audit 13.14): the port comes from the registry reader
    # (port_map.json SSoT) — the five hardcoded port literals are gone;
    # a missing allocation fails closed (a stale literal is the drift).
    from and_os.lib.health_grid.port_registry import (
        PortLookupError, primary_port)
    try:
        term_port = primary_port("and_terminal")
    except PortLookupError as err:
        print(f"[!] Порт-реестр: {err} — запуск AND_Terminal отменён.",
              file=sys.stderr)
        auto_log_telemetry("AND_Terminal Web Console launch FAILED "
                           "(port registry)", skill="sys.terminal")
        return 1

    # Check if already running on the allocated port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.3)
    is_running = (sock.connect_ex(("127.0.0.1", term_port)) == 0)
    sock.close()

    if is_running:
        print(f"ℹ️ [AnD os] AND_Terminal уже запущен на "
              f"http://127.0.0.1:{term_port}")
    else:
        print(f"🚀 [AnD os] Запуск AND_Terminal на порту {term_port}...")
        subprocess.Popen([sys.executable, server_script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.5)

    open_res = subprocess.run(
        [_require_binary("open"), f"http://127.0.0.1:{term_port}"])
    if open_res.returncode != 0:
        print(f"[!] Не удалось открыть браузер (rc={open_res.returncode}) — сервер может быть доступен вручную.", file=sys.stderr)

    # M-7 (13.12 kernel audit): the rc reflected `open(1)` (the browser
    # launcher), NOT server health — a dead server with a working browser
    # returned 0 (false green). The verdict now comes from the port probe.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    server_up = (probe.connect_ex(("127.0.0.1", term_port)) == 0)
    probe.close()
    if not server_up:
        print(f"[!] AND_Terminal: порт {term_port} НЕ отвечает после запуска.",
              file=sys.stderr)
    auto_log_telemetry("AND_Terminal Web Console launch", skill="sys.terminal")
    return 0 if server_up else 1

def cmd_vault(args: Any) -> None:
    """Шлюз безопасного взаимодействия с заметками Obsidian через mcp_vault_guard (Subsystem Delegation)."""
    from and_os.bin.cli_subsystems import get_subsystem
    sub = get_subsystem("vault")
    if sub:
        ret = sub.execute(args)
        if ret != 0:
            sys.exit(ret)
    else:
        print("Error: vault subsystem failed to load", file=sys.stderr)
        sys.exit(1)

def main() -> None:
    try:
        from and_os.lib.core.root_config import get_system_version
        current_ver = get_system_version(VAULT_ROOT)
    except Exception as err:
        # S-15 (26.11): announced fallback — a broken root_config must not
        # masquerade as a healthy version without operator signal.
        sys.stderr.write(f"[sys_cli:main] Notice: using fallback version ({err})\n")
        current_ver = "1.10.0"

    # UNIX Git-Style Fast-Path: If invoking a mapped subsystem command with --help or arguments,
    # register ONLY that targeted subsystem's parsers to bypass 59k function calls in monolithic argparse.
    # SYS_CLI_FORCE_FALLBACK=1 (test hook, 25.11 S-14): skip the fast path so
    # the monolithic fallback behavior of fast-path-only commands is testable.
    if (os.getenv("SYS_CLI_FORCE_FALLBACK") != "1"
            and len(sys.argv) > 1 and not sys.argv[1].startswith("-")):
        first_cmd = sys.argv[1]
        exec_started = False  # M-4: set once the subsystem's execute() begins
        try:
            from and_os.bin.cli_subsystems import get_subsystem
            sub_cls = get_subsystem(first_cmd)
            if sub_cls and hasattr(sub_cls, "register_subparsers"):
                fast_p = argparse.ArgumentParser(
                    prog=f"sys_cli.py",
                    description=f"AnD os v{current_ver} Unified Modular CLI"
                )
                fast_p.add_argument("--version", "-v", action="version", version=f"AnD os v{current_ver} (Production Release)")
                fast_subs = fast_p.add_subparsers(dest="command")
                sub_cls.register_subparsers(fast_subs)
                try:
                    f_args, f_unknown = fast_p.parse_known_args()
                    if getattr(f_args, "command", None) == first_cmd:
                        if hasattr(f_args, "extra_args") and f_unknown:
                            # passthrough subsystems own their trailing args
                            f_args.extra_args.extend(f_unknown)
                            f_unknown = []
                        # S-01 (25.11): unknown flags are a hard error, never
                        # a silent drop — the fast path swallowed them while
                        # the fallback parser below now refuses them (the
                        # `vacuum --dry-runn` = real-deletion vector).
                        if f_unknown:
                            fast_p.error(f"unknown arguments: {' '.join(f_unknown)}")
                        exec_started = True  # M-4: mutations begin HERE
                        ret = sub_cls.execute(f_args)
                        sys.exit(ret if isinstance(ret, int) else 0)
                except SystemExit as se:
                    # If parse_known_args triggered --help or syntax error exit, honor it immediately
                    sys.exit(se.code)
        except Exception as e:
            # M-4 (13.12 kernel audit): a subsystem that raised AFTER
            # execute() began had ALREADY mutated — falling through to
            # the monolithic parser would RE-EXECUTE the side-effecting
            # command from scratch (double execution). Refuse the
            # fallback once execution started; surface the failure.
            if exec_started:
                sys.stderr.write(
                    f"[sys_cli:fast_path] ERROR: subsystem '{first_cmd}' "
                    f"failed mid-execution ({type(e).__name__}: {e}) — "
                    f"refusing monolithic re-execution (M-4 double-side-"
                    f"effect guard); investigate before retrying.\n")
                sys.exit(3)
            # Safe Fallback to monolithic parser if lazy fast-path throws any unexpected error
            sys.stderr.write(f"[sys_cli:fast_path] Notice: fallback to monolithic parser ({e})\n")

    parser = argparse.ArgumentParser(description=f"AnD os v{current_ver} Unified Modular CLI")
    parser.add_argument("--version", "-v", action="version", version=f"AnD os v{current_ver} (Production Release)")
    subparsers = parser.add_subparsers(dest="command", help="Доступные команды")

    # Vault Backup (Enterprise Backup)
    p_bup = subparsers.add_parser("backup", help="Полное резервное копирование хранилища Obsidian Vault в WORK (лимит 5 ГБ)")
    p_bup.add_argument("--status", action="store_true", help="Проверить статус последнего бэкапа и здоровье контура")

    # Vault Guard MCP Gateway
    p_vg = subparsers.add_parser("vault", help="Шлюз MCP Vault Guard для безопасного чтения и правки заметок")
    p_vg_sub = p_vg.add_subparsers(dest="subaction", required=True)

    p_vg_read = p_vg_sub.add_parser("read", help="Безопасное точечное чтение заметки")
    p_vg_read.add_argument("path", help="Путь к заметке от корня vault")
    p_vg_read.add_argument("--section", help="Секция markdown (например, '## 23.10')")
    p_vg_read.add_argument("--max-lines", type=int, default=200, help="Лимит строк")

    p_vg_patch = p_vg_sub.add_parser("patch", help="Атомарный патч заметки с проверкой AST")
    p_vg_patch.add_argument("path", help="Путь к заметке от корня vault")
    p_vg_patch.add_argument("--target", required=True, help="Точная заменяемая строка")
    p_vg_patch.add_argument("--replacement", required=True, help="Новая строка")

    p_vg_fm = p_vg_sub.add_parser("set-frontmatter", help="Безопасное обновление метаданных")
    p_vg_fm.add_argument("path", help="Путь к заметке от корня vault")
    p_vg_fm.add_argument("--json", required=True, help="JSON-строка обновлений")

    p_vg_mv = p_vg_sub.add_parser("move", help="Атомарное переименование/перемещение с каскадным рефакторингом ссылок")
    p_vg_mv.add_argument("src", help="Исходный относительный путь к заметке")
    p_vg_mv.add_argument("dst", help="Новый относительный путь к заметке")

    # Event Bus (System Bus)
    p_evt = subparsers.add_parser("event", help="Шина событий (emit, list, clear)")
    p_evt.add_argument("action", choices=["emit", "list", "clear"], help="Действие над шиной событий")
    p_evt.add_argument("type", nargs="?", default="EVENT", help="Тип события для emit")
    p_evt.add_argument("payload", nargs="?", default="{}", help="Полезная нагрузка или сообщение")
    p_evt.add_argument("--source", default="cli", help="Источник события")
    p_evt.add_argument("-n", "--count", type=int, default=20, help="Количество выводимых событий")
    p_evt.add_argument("--json", action="store_true", help="Вывод в JSON")

    # App Deconstructor (Static Reverse Engineering & Architecture Dossier)
    p_decon = subparsers.add_parser("deconstruct", help="Декомпозиция и реверс-инжиниринг приложений и сервисов")
    p_decon.add_argument("target", help="Путь к сервису или приложению")
    p_decon.add_argument("--json", action="store_true", help="Вывод в JSON")
    p_decon.add_argument("--out", help="Сохранить Markdown-досье в файл")

    # Postmortem & TOC Bottleneck Analyzer
    p_pm = subparsers.add_parser("postmortem", help="Анализ спринта и узких мест продакшна по теории ограничений (TOC)")
    p_pm.add_argument("sprint", help="Имя или ID спринта/вехи (например: 'Mars_Sprint_42')")
    p_pm.add_argument("--file", help="Путь к JSON-файлу с задачами")
    p_pm.add_argument("--json", action="store_true", help="Вывод в JSON")
    p_pm.add_argument("--out", help="Сохранить отчет в Markdown-файл")

    # API & Microkernel Contract Generator
    p_cg = subparsers.add_parser("contract", help="Генерация типизированных OperationSpec контрактов микроядра")
    p_cg.add_argument("operation_id", help="Идентификатор операции (например: 'tasks.export')")
    p_cg.add_argument("--desc", help="Описание операции")
    p_cg.add_argument("--capabilities", nargs="*", default=["FS_READ"], help="Требуемые Capabilities")
    p_cg.add_argument("--params", help="JSON строка словаря параметров")
    p_cg.add_argument("--returns", help="JSON строка словаря возвращаемых полей")
    p_cg.add_argument("--idempotent", action="store_true", help="Идемпотентная операция")
    p_cg.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Script & Narrative Bible Extractor
    p_sb = subparsers.add_parser("bible", help="Экстракция Библии проекта, персонажей и локаций из сценария")
    p_sb.add_argument("script_file", help="Путь к сценарию или тексту")
    p_sb.add_argument("--json", action="store_true", help="Вывод в JSON")
    p_sb.add_argument("--out", help="Сохранить Библию в Markdown-файл")

    # Hybrid Animatic Director — the parser lives in cli_subsystems/sys_media.py
    # (MediaSubsystem, the SSoT since the 23.11 F-19 dedupe; the legacy copy
    # here was unreachable dead code and was removed per the operator's instruction)

    # Hybrid ComfyUI Render
    p_hr = subparsers.add_parser("hybrid-render", help="3D-to-AI стилизация через Multi-ControlNet ComfyUI")
    p_hr.add_argument("shot_id", help="Идентификатор шота")
    p_hr.add_argument("--prompt", required=True, help="Промпт стилизации")
    p_hr.add_argument("--depth", help="Путь к Depth пассу")
    p_hr.add_argument("--normal", help="Путь к Normal пассу")
    p_hr.add_argument("--lineart", help="Путь к Lineart пассу")
    p_hr.add_argument("--denoise", type=float, default=0.65, help="Сила денойза")
    p_hr.add_argument("--json", action="store_true", help="Вывод в JSON")
    p_hr.add_argument("--out", help="Сохранить спецификацию в файл")

    # Temporal Consistency Guard
    p_tc = subparsers.add_parser("consistency", help="Проверка темпоральной стабильности анимационной секвенции")
    p_tc.add_argument("sequence_dir", help="Путь к директории с секвенцией кадров")
    p_tc.add_argument("--threshold", type=float, default=0.15, help="Порог оптической дисперсии (фликеринга)")
    p_tc.add_argument("--json", action="store_true", help="Вывод в JSON")
    p_tc.add_argument("--out", help="Сохранить отчет аудита в файл")

    # Editorial OTIO Conform
    p_montage = subparsers.add_parser("montage", help="Генеративный видеомонтаж и оркестрация таймлайнов (Montage Hub)")
    p_montage.add_argument("montage_sub", nargs="?", default="info", choices=["info", "render", "pace", "ffmpeg"], help="Подкоманда montage_cli")
    p_montage.add_argument("extra_args", nargs=argparse.REMAINDER, help="Дополнительные флаги подкоманды")

    p_conf = subparsers.add_parser("conform", help="Конформ монтажного таймлайна (OpenTimelineIO / EDL / XML)")
    p_conf.add_argument("sequence", help="Имя или ID секвенции (e.g. Mars_Sq01)")
    p_conf.add_argument("--edl", help="Путь к CMX 3600 EDL файлу или строка")
    p_conf.add_argument("--shots", help="JSON список шотов или путь к JSON файлу")
    p_conf.add_argument("--fps", type=float, default=24.0, help="Частота кадров (FPS)")
    p_conf.add_argument("--handles", type=int, default=8, help="Запас кадров по краям (Handles)")
    p_conf.add_argument("--roundtrip", help="JSON словарь версий шотов для обновления в таймлайне")
    p_conf.add_argument("--json", action="store_true", help="Вывод в JSON")
    p_conf.add_argument("--out", help="Сохранить таймлайн в файл (.otio / .json / .md)")

    # App Bridge
    p_app = subparsers.add_parser("app", help="Управление связью с внешними веб-приложениями (status/blueprint)")
    p_app.add_argument("--blueprint", type=str, help="Сгенерировать архитектурный промпт-паспорт для ID приложения")

    # Project Registry
    p_proj = subparsers.add_parser("project", help="Управление реестром проектов и онбординг (Pulsar / Xcode)")
    p_proj.add_argument("subaction", nargs="?", choices=["list", "pulsar", "xcode"], default="list", help="Действие: list, pulsar или xcode")
    p_proj.add_argument("--scan", action="store_true", help="Сканировать приложения в рабочей директории")
    p_proj.add_argument("--sync", action="store_true", help="Синхронизировать паспорта в Obsidian")
    p_proj.add_argument("--name", help="Название сервиса или игры")
    p_proj.add_argument("--desc", help="Описание проекта или концепции")
    p_proj.add_argument("--category", default="Web Dashboard", help="Категория (для Pulsar)")
    p_proj.add_argument("--type", default="iOS Game / SpriteKit", help="Тип (для Xcode)")
    p_proj.add_argument("--port", type=int, help="Сетевой TCP порт")
    p_proj.add_argument("--status", choices=["production", "active", "in_development", "concept"], default="active")
    p_proj.add_argument("--repo", help="Путь к исходникам")
    p_proj.add_argument("--source", help="Путь к исходникам Xcode")
    p_proj.add_argument("--tags", help="Теги через запятую")

    # Context Router
    p_ctx = subparsers.add_parser("context", help="БД-индекс и маршрутизация CONTEXT.md (индексация, route/relate). Интегралити карт и фоновые синки — подкоманда `sync`")
    p_ctx.add_argument("--sync", action="store_true", default=True, help="Запуск полной индексации контекстов")

    # Route
    p_route = subparsers.add_parser("route", help="Быстрая маршрутизация задачи к нужному CONTEXT.md")
    p_route.add_argument("query", type=str, help="Текст задачи для поиска подходящих контекстов")

    # Relate (Smart Connections / Semantic Linking)
    p_relate = subparsers.add_parser("relate", help="Семантический поиск связанных заметок и выжимок (Smart Connections)")
    p_relate.add_argument("target", type=str, help="Путь к заметке или файлу для поиска связанных документов")

    # Asset Indexer
    p_asset = subparsers.add_parser("asset", help="Индексация не-MD ассетов (медиа, архивы, гигабайты файлов)")
    p_asset.add_argument("--sync", action="store_true", default=True, help="Запуск полной индексации ассетов")

    # Link Guard (AnD os Связи и Зависимости)
    p_links = subparsers.add_parser("links", help="Служба аудита и авто-починки связей, ссылок и симлинков в and_os/")
    p_links.add_argument("--fix", action="store_true", help="Автоматически починить устаревшие ссылки")
    p_links.add_argument("--verbose", "-v", action="store_true", help="Подробный отчет по битым ссылкам")
    p_links.add_argument("--json", action="store_true", help="Вывод отчета в формате JSON")

    # Pre-Flight Sync (Rule №47)
    p_pf = subparsers.add_parser("preflight", help="Предстартовый аудит структуры и двусторонняя синхронизация дельты с Pulsar/Terminal")
    p_pf.add_argument("--hours", type=float, default=12.0, help="Глубина сканирования изменений в часах (default: 12.0)")

    # Init Service
    p_init = subparsers.add_parser("init", help="Стартовая инициализация и каскадный аудит сессии")
    p_init.add_argument("--check-only", action="store_true", help="Только диагностика")
    p_init.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Audit
    p_audit = subparsers.add_parser("audit", help="Запуск векторного аудита системы AnD os v1.10.0")
    audit_mode = p_audit.add_mutually_exclusive_group()
    audit_mode.add_argument("--fix", action="store_true", help="Автоматически исправить дефекты")
    audit_mode.add_argument("--read-only", action="store_true", help="Проверка без телеметрии, кэша и байткода")
    p_audit.add_argument("--compact", "-c", action="store_true", help="Токеноэффективная экспресс-сводка (1 строка для LLM)")
    p_audit.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Sync
    p_sync = subparsers.add_parser("sync", help="Интегралити карт CONTEXT.md и 4 фоновых синка (state, taskdb, blueprint, toolchain). БД-индекс CONTEXT.md — подкоманда `context`")
    p_sync.add_argument("--fix", action="store_true", help="Автоматически исправить расхождения")
    p_sync.add_argument("--path", type=str, default="", help="Каталог для проверки")
    p_sync.add_argument("--parallel", action="store_true", help="Параллельный асинхронный запуск фоновых задач синхронизации")

    # State
    p_state = subparsers.add_parser("state", help="Управление состояниями доменов")
    p_state.add_argument("--get", type=str, help="Получить состояние домена")
    p_state.add_argument("--get-all", action="store_true", help="Получить состояние всех доменов")
    p_state.add_argument("--sync-auto", action="store_true", help="Авто-синхронизация состояний из frontmatter .md заметок")
    p_state.add_argument("--set", type=str, help="Домен для установки")
    p_state.add_argument("--key", type=str, help="Ключ состояния")
    p_state.add_argument("--val", type=str, help="Значение состояния")

    # Chunk
    p_chunk = subparsers.add_parser("chunk", help="Умный чанкинг сценариев и книг")
    p_chunk.add_argument("--file", type=str, required=True, help="Путь к файлу")
    p_chunk.add_argument("--act", type=int, help="Номер акта")
    p_chunk.add_argument("--episode", type=int, help="Номер эпизода")
    p_chunk.add_argument("--chapter", type=int, help="Номер главы")

    # TaskDB
    p_task = subparsers.add_parser("taskdb", help="Локальная БД задач SQLite и Dashboard")
    p_task.add_argument("--index", action="store_true", help="Индексация всех задач Vault")
    p_task.add_argument("--query", action="store_true", help="Вывод незавершенных задач")
    p_task.add_argument("--domain", type=str, help="Фильтр по домену")
    # S-02 (25.11): cmd_taskdb reads args.canvas — the parser never declared
    # it, so bare `taskdb` crashed with a guaranteed AttributeError.
    p_task.add_argument("--canvas", action="store_true", help="Построение канваса задач")

    # Plan
    p_plan = subparsers.add_parser("plan", help="Генерация карты процессов Post-Prompt Execution DAG")
    p_plan.add_argument("--task", type=str, required=True, help="Текст задачи")
    p_plan.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Closed Loop (Autonomous Hermetic Pipeline)
    p_cl = subparsers.add_parser("closed-loop", help="Автономный закрытый контур регистрации артефактов (closed_loop.py)")
    p_cl.add_argument("cl_args", nargs=argparse.REMAINDER, help="Аргументы для closed_loop.py")

    # Task Verify (R3 executable done, 22.11)
    p_tv = subparsers.add_parser("taskverify", help="R3 executable done: verify_cmd контракты задач (register/run/wip/status)")
    p_tv.add_argument("tv_args", nargs=argparse.REMAINDER, help="Аргументы для task_verify_cli.py")

    # Memory Effectiveness (R1, 22.11)
    p_mem = subparsers.add_parser("memory", help="Эффективность памяти (R1): canary store-to-retrieve тест")
    p_mem.add_argument("memory_verb", choices=["canary"], help="canary - детерминированный канареечный прогон (store -> find -> assert -> cleanup)")
    p_mem.add_argument("--keep", action="store_true", help="Не убирать артефакты (только для отладки)")

    # Memory Dream (R6, 22.11): declared daemon-writer, nightly consolidator
    p_dream = subparsers.add_parser("dream", help="R6 dream: детерминированный консолидатор памяти (4 фазы, dry-run по умолчанию)")
    p_dream.add_argument("--apply", action="store_true", help="Write-режим (по умолчанию dry-run: мутаций нет)")
    p_dream.add_argument("--domain", default=None, help="Ограничить cap одной категорией")
    p_dream.add_argument("--cap", type=int, default=200, help="Макс. записей индекса на домен (по умолчанию 200)")

    # Router ROI (T2): routing quality measurement
    p_route = subparsers.add_parser("routing", help="T2 router ROI: логирование решений маршрутизации и 31-дневный routing-quality отчёт")
    p_route_sub = p_route.add_subparsers(dest="routing_action", required=True)
    p_route_log = p_route_sub.add_parser("log", help="Записать одно решение маршрутизации")
    p_route_log.add_argument("--skill", required=True, help="Маршрутизированный скилл")
    p_route_log.add_argument("--outcome", choices=["success", "redone", "misroute"], required=True, help="Исход: success=решило задачу, redone=переделка, misroute=не тот скилл")
    p_route_log.add_argument("--note", default="", help="Краткий контекст (<=200 символов)")
    p_route_log.add_argument("--session", default=None, help="Session id (хранятся последние 8 символов)")
    p_route_rep = p_route_sub.add_parser("report", help="Routing-quality отчёт (31 день по умолчанию)")
    p_route_rep.add_argument("--days", type=int, default=31, help="Окно отчёта в днях")
    p_route_rep.add_argument("--json", action="store_true", help="Машинночитаемый вывод")

    # Pack (Context Bundler & Code AST Shrinker)
    p_pack = subparsers.add_parser("pack", help="Сжатый пакет контекста домена или сжатие кода AST (Think in Code / Правило №16)")
    p_pack.add_argument("domain", help="Целевой домен или путь к Python файлу при --code")
    p_pack.add_argument("--code", action="store_true", help="Сжатие Python файла в AST-сигнатуру (80-90%% экономии токенов)")
    p_pack.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Skills Stack & Parallel Auditor (Skill Operating Stack - SOS)
    p_skills = subparsers.add_parser("skills", help="Параллельный многопоточный аудит и управление стеком скиллов (SOS)")
    p_skills.add_argument("--probe", action="store_true", help="Запустить канареечные самопроверки скиллов (probe_cmd)")
    p_skills.add_argument("--dormancy", action="store_true", help="Запустить ревизию неактивности скиллов (>3 месяцев)")
    p_skills.add_argument("--search", type=str, help="Поиск внешних агентских скиллов в репозиториях (External Skills Gateway)")
    p_skills.add_argument("--inspect", type=str, help="Инспекция внешнего скилла без установки (repo или URL)")
    p_skills.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Microkernel Skill Bus & Interop OS Gateway
    p_skill = subparsers.add_parser("skill", help="Единый шлюз микроядра к модулям-скиллам (run, ref, info, pipe, list, lint, verify)")
    p_skill.add_argument("skill_action", choices=["run", "ref", "info", "pipe", "list", "lint", "verify"], help="Действие шлюза")
    p_skill.add_argument("skill_name", nargs="?", help="Имя целевого скилла")
    p_skill.add_argument("consumer", nargs="?", help="Имя второго скилла (только для pipe)")
    p_skill.add_argument("--topic", help="Раздел референса (только для ref)")
    p_skill.add_argument("--list", action="store_true", help="Список доступных топиков (для ref)")
    p_skill.add_argument("--json", action="store_true", help="Формат JSON")
    p_skill.add_argument("extra_args", nargs=argparse.REMAINDER, help="Дополнительные аргументы для выполнения")

    # Daemon (macOS LaunchAgents & Pulsar Port Guard)
    p_daemon = subparsers.add_parser("daemon", help="Управление фоновыми демонами macOS и сервисами Pulsar (Правило №28)")
    p_daemon.add_argument("action", choices=["status", "restart", "trigger"], help="Действие над демонами (trigger = ручной запуск on-demand сервиса)")
    p_daemon.add_argument("pos_target", nargs="?", default="", help="Имя сервиса (позиционный аргумент)")
    p_daemon.add_argument("--target", type=str, default="", help="Имя сервиса (флаг)")
    p_daemon.add_argument("--timeout", type=float, default=600.0, help="Максимальное ожидание завершения trigger-запуска, сек (default 600)")

    # Islands (9 Logical Islands Archipelago & Deep Info)
    p_islands = subparsers.add_parser("islands", help="Сводка 9 логических островов и детальный паспорт (--info <1-9>)")
    p_islands.add_argument("--info", type=int, choices=range(1, 10), help="Номер острова (1-9) для вывода детального системного паспорта")

    # Status (UNIX-like Non-Formal Health & Liveness Grid)
    p_status = subparsers.add_parser("status", help="Глубокая фактическая проверка здоровья и liveness-пробы сервисов (UNIX probe)")
    p_status.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Boot (Darwin / OS 4.0 Init & Diagnostics)
    p_boot = subparsers.add_parser("boot", help="Быстрый старт системы и экран готовности (Runlevel 5 Init)")
    p_boot.add_argument("--no-notify", action="store_true", help="Не отправлять тихое уведомление macOS")

    # Proc (Linux/Darwin Virtual State Mesh)
    p_proc = subparsers.add_parser("proc", help="Виртуальное пространство телеметрии /proc (0-Token Reading)")
    p_proc.add_argument("--sync", action="store_true", help="Обновить файлы состояния /proc")
    p_proc.add_argument("--cat", type=str, help="Прочитать файл состояния (sys, daemons, islands, tasks)")

    # Snapshot (APFS Native CoW & Manifest Snapshots)
    p_snap = subparsers.add_parser("snapshot", help="File-level APFS shadow: micro-снимки и откат отдельных файлов (apfs_shadow). Tree-level — подкоманда `checkpoint`")
    p_snap.add_argument("action", choices=["create", "list", "micro", "shadow", "rollback"], help="Действие со снимком")
    p_snap.add_argument("--target", type=str, default="", help="Целевой файл для shadow-снапшота или отката")
    p_snap.add_argument("--id", type=str, default="", help="Идентификатор снимка для отката")
    p_snap.add_argument("-m", "--comment", type=str, default="", help="Описание снимка")

    # Notify (macOS Silent Notification Center Bridge)
    p_notif = subparsers.add_parser("notify", help="Отправка тихого уведомления в Центр Уведомлений macOS")
    p_notif.add_argument("title", type=str, help="Заголовок уведомления")
    p_notif.add_argument("message", type=str, help="Текст уведомления")
    p_notif.add_argument("--subtitle", type=str, default="", help="Подзаголовок")

    # Env (Runtimes & Installed Libraries Standard)
    p_env = subparsers.add_parser("env", help="Регламент рантаймов (Python, Node.js, Git) и установленных библиотек")
    p_env.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    # Vacuum (System Cleaner & Garbage Collector)
    p_vacuum = subparsers.add_parser("vacuum", help="Системный санитар и очистка от временных файлов (.DS_Store, *.bak, __pycache__)")
    p_vacuum.add_argument("--target", choices=["all", "vault", "pulsar"], default="all", help="Область очистки (по умолчанию all)")
    p_vacuum.add_argument("--dry-run", action="store_true", help="Режим сканирования без удаления файлов")

    # ComfyUI (Node Registry & Update Regression Guard)
    p_comfy = subparsers.add_parser("comfy", help="База версий нод ComfyUI и проверка совместимости при обновлениях")
    p_comfy.add_argument("--verify", action="store_true", help="Верификация совместимости нод с глобальным реестром")
    p_comfy.add_argument("--target", type=str, help="Путь к конкретному workflow JSON для проверки")
    p_comfy.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    # Top (Autonomous Rich TUI Dashboard)
    p_top = subparsers.add_parser("top", help="Интерактивный TUI-дашборд состояния системы (Live System Top)")

    # Terminal (AND_Terminal Web GUI Console)
    p_term = subparsers.add_parser("terminal", help="Запуск визуального веб-терминала AND_Terminal (:8099)")

    # Toolchain & Runtime Parity Manager (Rule #68)
    p_tc = subparsers.add_parser("toolchain", help="Управление и проверка соответствия тулчейна золотому стандарту (Rule #68)")
    p_tc.add_argument("action", choices=["status", "check", "sync"], help="Действие: status (отчет), check (проверка), sync (синхронизация .venv)")

    # Component Lifecycle Engine (Rule 41 & 42)
    p_reg_sk = subparsers.add_parser("register-skill", help="Безопасная регистрация нового скилла со всеми манифестами")
    p_reg_sk.add_argument("--name", required=True, help="Имя скилла (kebab-case)")
    p_reg_sk.add_argument("--desc", required=True, help="Краткое описание")
    p_reg_sk.add_argument("--domain", default="General", help="Домен скилла")
    p_reg_sk.add_argument("--tags", help="Теги через запятую")

    p_reg_mod = subparsers.add_parser("register-module", help="Изолированная регистрация нового python-модуля в целевой хаб")
    p_reg_mod.add_argument("--hub", choices=["doc_hub", "tracker_hub", "cg_workspace", "terminal"], required=True, help="Целевой фасадный хаб")
    p_reg_mod.add_argument("--name", required=True, help="Имя модуля (snake_case)")
    p_reg_mod.add_argument("--src", required=True, help="Путь к исходному скрипту .py")
    p_reg_mod.add_argument("--role", required=True, help="Роль модуля в пайплайне")
    # S-02 (25.11): the cmd code reads args.commands — undeclared, every
    # register-module call crashed with AttributeError.
    p_reg_mod.add_argument("--commands", default=None, help="CLI-команды модуля через запятую")

    p_reg_know = subparsers.add_parser("register-knowledge", help="Сквозная регистрация нового знания со связью с Островами, CONTEXT и поиском")
    p_reg_know.add_argument("--title", required=True, help="Название книги/статьи")
    p_reg_know.add_argument("--author", default="", help="Автор книги/материала")
    p_reg_know.add_argument("--category", default="Управление", help="Категория (Управление, Эффективность, Ии, Лидерство, etc.)")
    p_reg_know.add_argument("--island", default="", help="Целевой Остров (clippings, cg_core, ta_bu, story, book, etc.)")
    p_reg_know.add_argument("--essence", default="", help="Краткая практическая суть")
    p_reg_know.add_argument("--for-whom", default="", dest="for_whom", help="Целевая аудитория и роли")
    p_reg_know.add_argument("--competence", default="", help="Компетенция для матрицы компетенций")
    p_reg_know.add_argument("--skill", default="", help="Связанный скилл системы (напр. status-report)")
    p_reg_know.add_argument("--tasks", default="", help="Решаемые прикладные задачи")
    p_reg_know.add_argument("--tags", default="", help="Теги через запятую")
    p_reg_know.add_argument("--content", default="", help="Основной текст/принципы")
    p_reg_know.add_argument("--checklist", default="", help="Пункты чек-листа через точку с запятой (;)")

    # Clinical Health Registration
    p_reg_hlth = subparsers.add_parser("register-health", help="Сквозная регистрация медицинского факта (анализ/прием) в тайм-серию и подостров")
    p_reg_hlth.add_argument("--patient", required=True, choices=["operator", "the patient", "yulia", "pavel", "mom"], help="ID пациента")
    p_reg_hlth.add_argument("--type", choices=["fact", "consultation"], default="fact", help="Тип записи (fact или consultation)")
    p_reg_hlth.add_argument("--date", required=True, help="Дата (YYYY-MM-DD)")
    p_reg_hlth.add_argument("--name", required=True, help="Название маркера или диагноза")
    p_reg_hlth.add_argument("--key", default="", help="Ключ маркера (wbc, crp, alt, etc.)")
    p_reg_hlth.add_argument("--value", default="0", help="Значение показателя")
    p_reg_hlth.add_argument("--unit", default="", help="Единица измерения")
    p_reg_hlth.add_argument("--ref-low", default="", dest="ref_low", help="Нижняя граница нормы")
    p_reg_hlth.add_argument("--ref-high", default="", dest="ref_high", help="Верхняя граница нормы")
    p_reg_hlth.add_argument("--lab", default="ИНВИТРО", help="Лаборатория")
    p_reg_hlth.add_argument("--specialty", default="Терапевт", help="Специальность врача")
    p_reg_hlth.add_argument("--icd10", default="", help="Код МКБ-10")
    p_reg_hlth.add_argument("--recommendations", default="", help="Назначения и рекомендации")
    p_reg_hlth.add_argument("--doctor", default="", help="ФИО врача")
    p_reg_hlth.add_argument("--clinic", default="", help="Клиника")
    p_reg_hlth.add_argument("--source", default="", help="Документ-источник")

    # Sovereign Air-Gap Finance Registration
    p_reg_fin = subparsers.add_parser("register-finance", help="Сквозная регистрация финансового баланса или притока капитала (Air-Gap)")
    p_reg_fin.add_argument("--account", required=True, choices=["broker_account", "broker_account", "capital_account", "capital_account"], help="Счет брокера")
    p_reg_fin.add_argument("--type", choices=["snapshot", "cashflow"], default="snapshot", help="Тип записи (snapshot или cashflow)")
    p_reg_fin.add_argument("--total", required=True, help="Общая стоимость счета или сумма притока")
    p_reg_fin.add_argument("--pnl-rub", default="0", dest="pnl_rub", help="P/L в рублях")
    p_reg_fin.add_argument("--pnl-pct", default="0", dest="pnl_pct", help="P/L в процентах")
    p_reg_fin.add_argument("--cash", default="0", help="Остаток свободных денежных средств (кэш)")
    p_reg_fin.add_argument("--flow", default="DIVIDEND", choices=["DIVIDEND", "COUPON", "CONTRIBUTION"], help="Тип притока")
    p_reg_fin.add_argument("--ticker", default="", help="Тикер актива")
    p_reg_fin.add_argument("--date", default="", help="Дата операции/среза (YYYY-MM-DD)")
    p_reg_fin.add_argument("--note", default="", help="Примечание")
    p_reg_fin.add_argument("--source", default="", help="Документ-источник")

    # Finance Master Bridge & Portfolio Engine
    p_fin = subparsers.add_parser("finance", help="Сжатый токено-эффективный срез инвестиционного капитала (Net Worth, БКС, Альфа, P&L)")
    p_fin.add_argument("--broker", choices=["broker_account", "alfa"], help="Фильтр по брокеру (broker_account или alfa)")
    p_fin.add_argument("--summary", action="store_true", help="Сжатая сводка Net Worth (50 токенов)")
    p_fin.add_argument("--check", action="store_true", help="Проверка целостности базы и Air-Gap защиты")
    p_fin.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    # Closed-Loop Tasks Registration & Production Pulse
    p_reg_tsk = subparsers.add_parser("register-task", help="Регистрация задачи со всеми подзадачами в доску Tasks/ и в SQLite")
    p_reg_tsk.add_argument("--project", required=True, choices=["mars", "kot", "pm", "Studio", "general"], help="Целевой проект/доска")
    p_reg_tsk.add_argument("--title", required=True, help="Основная задача")
    p_reg_tsk.add_argument("--subtasks", default="", help="Подзадачи через точку с запятой (;)")
    p_reg_tsk.add_argument("--priority", default="normal", choices=["normal", "high", "urgent"], help="Приоритет")
    p_reg_tsk.add_argument("--due", default="", help="Дедлайн (YYYY-MM-DD)")
    p_reg_tsk.add_argument("--section", default="", help="Секция на доске (H2)")

    p_tasks = subparsers.add_parser("tasks", help="Мгновенный производственный пульс студии и оперативный контроль задач")
    p_tasks.add_argument("--pulse", action="store_true", help="Сжатый оперативный пульс (<50 токенов)")
    p_tasks.add_argument("--project", choices=["mars", "kot", "pm", "Studio"], help="Фильтр по проекту")
    p_tasks.add_argument("--complete", default="", help="Отметить задачу выполненной (- [x])")
    p_tasks.add_argument("--check", action="store_true", help="Проверка базы задач SQLite")
    p_tasks.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    # VFS Reactive Engine & Automated Context Projector
    p_vfs = subparsers.add_parser("vfs", help="Реактивная виртуальная файловая система и авто-проектор контекстов")
    p_vfs.add_argument("--status", action="store_true", help="Статус VFS и фонового демона")
    p_vfs.add_argument("--pulsar", action="store_true", help="Матрица сервисов и модулей Pulsar Space")
    p_vfs.add_argument("--find", type=str, help="Мгновенный поиск файлов по SQLite индексу")
    p_vfs.add_argument("--island", type=str, help="Фильтр по острову (1-9)")
    p_vfs.add_argument("--ext", type=str, help="Фильтр по расширению файла")
    p_vfs.add_argument("--sync", action="store_true", help="Полная синхронизация VFS индекса")
    p_vfs.add_argument("--start", action="store_true", help="Запуск фонового демона VFS")
    p_vfs.add_argument("--stop", action="store_true", help="Остановка фонового демона VFS")

    # telemetry_sync Deep Intelligence Weekly Engine
    p_telemetry_sync = subparsers.add_parser("telemetry_sync", help="Еженедельный глубокий анализ и синхронизация биометрии telemetry_sync Connect")
    p_telemetry_sync.add_argument("--mock", action="store_true", help="Использовать верифицированный профильный датасет")
    p_telemetry_sync.add_argument("--json", action="store_true", help="Вывод в формате JSON")
    # Health Intelligence Master Orchestrator
    p_health = subparsers.add_parser("health", help="Единый кросс-синтез контура здоровья (клиника + анализы + telemetry_sync + InBody)")
    p_health.add_argument("--patient", choices=["operator", "the patient", "yulia", "pavel", "mom"], help="ID пациента для сжатой клинической сводки")
    p_health.add_argument("--summary", action="store_true", help="Сжатый токено-эффективный отчет по пациенту (50 токенов)")
    p_health.add_argument("--check", action="store_true", help="Проверка целостности базы и изоляции подостровов")
    p_health.add_argument("--json", action="store_true", help="Вывод в формате JSON")
    # Quick Knowledge Finder
    p_find = subparsers.add_parser("find", help="Быстрый точечный поиск по базе знаний (Think in Code Retrieval, экономия токенов)")
    p_find.add_argument("query", nargs="*", help="Поисковые термины")
    p_find.add_argument("--category", "-c", help="Фильтр по категории")
    p_find.add_argument("--limit", "-l", type=int, default=4, help="Максимум результатов")
    p_find.add_argument("--json", action="store_true", help="Вывод в формате JSON")
    # Zero-Touch System Bootstrap & Portability Engine
    p_boot = subparsers.add_parser("bootstrap", help="Проверка готовности к переносу и авто-развертывание системы на новом компьютере")
    p_boot.add_argument("--install", action="store_true", help="Автоматически установить недостающие pip-зависимости")
    p_boot.add_argument("--json", action="store_true", help="Вывод в формате JSON")
    # Cascade Dependency & Information Engine
    p_dep = subparsers.add_parser("dep", help="Анализ информационных связей и каскадное авто-обновление зависимых файлов")
    p_dep.add_argument("--propagate", action="store_true", help="Выполнить каскадное обновление зависимостей")
    p_dep.add_argument("--mermaid", action="store_true", help="Вывести Mermaid-код графа зависимостей")
    p_dep.add_argument("--json", action="store_true", help="Вывод в формате JSON")
    # Document Intelligence Facade
    p_doc = subparsers.add_parser("doc", help="Анализ и конвертация документов (MarkItDown, PDF Twin, OCR, Excel)")
    p_doc.add_argument("file", help="Путь к целевому файлу документа")
    p_doc.add_argument("--ocr", action="store_true", help="Распознавание текста на изображениях (OCR)")
    p_doc.add_argument("--twin", action="store_true", help="Генерация Markdown-двойника для PDF")
    p_doc.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    # Production Trackers Facade
    p_track = subparsers.add_parser("track", help="Синхронизация трекеров продакшна (Ftrack, Weeek, Mattermost)")
    p_track.add_argument("service", choices=["ftrack", "weeek", "mattermost", "all"], help="Целевой сервис")
    p_track.add_argument("--project", choices=["mars", "kot", "all"], default="mars", help="Проект студии (mars / kot)")
    p_track.add_argument("--report", action="store_true", help="Сформировать продюсерский отчет")
    p_track.add_argument("--gantt", action="store_true", help="Экспорт данных в диаграмму Ганта")
    p_track.add_argument("--inspect", action="store_true", help="Аудит структуры и каналов/полей (Ftrack / Mattermost)")
    p_track.add_argument("--verify", action="store_true", help="Проверка целостности локального среза (raw_latest)")
    p_track.add_argument("--export", action="store_true", help="Бережный поэтапный экспорт из API")
    p_track.add_argument("--summary", action="store_true", help="Компактная сводка из локального кэша (< 1000 токенов)")
    p_track.add_argument("--channel", type=str, help="Имя или фильтр канала Mattermost")
    p_track.add_argument("--search", type=str, help="Поисковый запрос по сообщениям")
    p_track.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    # 3D & Graphics Facade
    p_cg = subparsers.add_parser("cg", help="Управление 3D пайплайном, сценами и нодами ComfyUI")
    p_cg.add_argument("action", choices=["nodes", "graph", "scenes", "bridge"], help="Действие")
    p_cg.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    # System Utilities Facade (Rule №54 Holistic Connection)
    p_tools = subparsers.add_parser("tools", help="Универсальный фасад системных утилит (smoke, ui-inspect, native-build, check, graph)")
    p_tools.add_argument("utility", choices=[
        "smoke", "ui-inspect", "app-check", "build-native", "graph", "gen-ctx",
        "health-bridge", "ftrack-cache", "board-parser", "trim-output", "graph-orphans",
        "schema-validator", "link-orphans", "clean-links", "tags-links", "webdav-fix",
        "budget-calc", "convert-doc", "telemetry_sync", "yt-analyze", "career-radar",
        "kot-sync", "mars-sync", "mirror", "architect"
    ], help="Имя целевой системной утилиты")
    p_tools.add_argument("extra_args", nargs="*", help="Аргументы для целевой утилиты")

    # Blast Radius Trash (Rule №53)
    p_trash = subparsers.add_parser("trash", help="Безопасное перемещение файла в корзину (.trash/) без физического удаления")
    p_trash.add_argument("target", help="Путь к файлу для перемещения в корзину")

    # Continuous Learning & Pattern Compilation Engine
    p_learn = subparsers.add_parser("learn", help="Автономное извлечение и сохранение инженерного опыта и решений в Obsidian Knowledge Graph")
    p_learn.add_argument("--topic", required=True, help="Тема или название обнаруженного паттерна")
    p_learn.add_argument("--domain", choices=["blender", "comfyui", "davinci", "swift", "xcode", "core", "user", "story", "article", "process", "finance"], default="core", help="Технологический домен")
    p_learn.add_argument("--problem", required=True, help="Описание возникшей проблемы или симптома")
    p_learn.add_argument("--solution", required=True, help="Верифицированное решение или паттерн")
    p_learn.add_argument("--tags", help="Дополнительные теги через запятую")
    # Strategic Context Compaction Facade
    p_compact = subparsers.add_parser("compact", help="Аудит и контроль бюджета контекста сессии, стратегическая компактификация")
    p_compact.add_argument("--status", action="store_true", help="Показать текущий статус использования контекста и счетчик действий")
    p_compact.add_argument("--reset", action="store_true", help="Сбросить счетчик сессии после успешной компактификации")
    p_compact.add_argument("--phase-check", nargs=2, metavar=("CURR", "TGT"), help="Проверить безопасность перехода между фазами (напр. PHASE_2 PHASE_3)")

    # Minimal-Diffs Build Error Resolver Facade
    p_bfix = subparsers.add_parser("build-fix", help="Хирургическое устранение ошибок сборки и синтаксиса с минимальными диффами")
    p_bfix.add_argument("--verify", help="Путь к файлу для верификации компиляции")
    p_bfix.add_argument("--file", help="Целевой файл для применения исправления")
    p_bfix.add_argument("--old", help="Исходная подстрока для точечной замены")
    p_bfix.add_argument("--new", help="Новая исправленная подстрока")

    # Video Pass & Playblast Technical Harness
    p_vh = subparsers.add_parser("video-harness", help="Технический аудит и ОТК видео-плейбластов и пассов глубины перед ComfyUI")
    p_vh.add_argument("--check", nargs="+", help="Путь к плейбласту и опционально пассу глубины")

    # Skeleton Engine Facade
    p_skel = subparsers.add_parser("skeleton", help="Генерация эталонных архитектурных каркасов (iOS SpriteKit, CG Tools)")
    p_skel.add_argument("--ios", nargs=2, metavar=("DIR", "NAME"), help="Развернуть нативный Swift/SpriteKit каркас игры")

    # Codemap Architecture Engine
    p_cmap = subparsers.add_parser("codemap", help="Генерация компактных 0-токенных карт архитектуры классов и функций")
    p_cmap.add_argument("--dir", required=True, help="Целевой каталог для сканирования")
    p_cmap.add_argument("--title", help="Заголовок архитектурной карты")

    # Runtime Statusline Beacon
    p_sline = subparsers.add_parser("statusline", help="Вывод однострочного терминального маяка состояния ядра и контекста")
    p_sline.add_argument("--no-color", action="store_true", help="Отключить ANSI цвета")

    # Fast 8-Phase Pre-Flight Verification Loop
    p_rules = subparsers.add_parser("rules", help="Компиляция и аудит быстрого индекса правил (Rules Fast Index)")
    p_rules.add_argument("action", choices=["compile", "verify", "status"], default="compile", nargs="?", help="Действие: compile или verify")

    p_hooks = subparsers.add_parser("hooks", help="Аппаратный аудит и статус жизненного цикла хуков (SessionStart, PreToolUse)")
    # M-5 (13.12 kernel audit): verify/test were STATUS NO-OPS (same
    # static audit as status, different name) — the help no longer
    # implies an active probe.
    p_hooks.add_argument("action", choices=["status", "verify", "test"], default="status", nargs="?",
                         help="Действие: status (синонимы verify/test — тот же статический аудит, активного пробирования нет)")

    p_ver = subparsers.add_parser("verify", help="8-фазный предкоммитный фильтр качества (синтаксис, типы, clean code, секреты, тесты, diff, память, правила)")
    p_ver.add_argument("paths", nargs="*", help="Файлы или каталоги для точечной верификации")
    p_ver.add_argument("--json", action="store_true", help="Машиночитаемый JSON вывод")
    p_ver.add_argument("--verbose", "-v", action="store_true", help="Развернутый вывод отчёта")

    # Release Ledger Engine (SQLite & Changelog Architecture)
    p_rel = subparsers.add_parser("release", help="Управление версиями системы и журналом релизов на базе SQLite (Rule #55)")
    p_rel_sub = p_rel.add_subparsers(dest="subaction", required=True)
    
    p_rel_bump = p_rel_sub.add_parser("bump", help="Зафиксировать новую версию в SQLite и обновить проекции")
    p_rel_bump.add_argument("version", help="Номер версии (например: '9.5.0')")
    p_rel_bump.add_argument("--summary", required=True, help="Краткая суть релиза (1-2 предложения)")
    p_rel_bump.add_argument("--changes", nargs="+", required=True, help="Список ключевых изменений")
    p_rel_bump.add_argument("--type", choices=["MAJOR", "MINOR", "PATCH"], default="MINOR", help="Тип релиза")
    p_rel_bump.add_argument("--components", default="core", help="Затронутые компоненты системы")

    p_rel_list = p_rel_sub.add_parser("list", help="Показать историю релизов из SQLite")
    p_rel_list.add_argument("-n", "--limit", type=int, default=10, help="Количество выводимых релизов")
    p_rel_list.add_argument("--json", action="store_true", help="Вывод в формате JSON")

    p_rel_show = p_rel_sub.add_parser("show", help="Показать детали конкретной версии")
    p_rel_show.add_argument("version", nargs="?", default="", help="Версия для просмотра (по умолчанию последняя)")

    p_rel_sync = p_rel_sub.add_parser("sync", help="Синхронизировать RELEASE_LEDGER.json и CHANGELOG.md из SQLite")

    # APFS CoW & Git Checkpoint Engine
    p_cp = subparsers.add_parser("checkpoint", help="Tree-level CoW: снимки и откат каталогов/рабочей области (checkpoint_manager). File-level — подкоманда `snapshot`")
    p_cp.add_argument("action", choices=["create", "verify", "rollback", "list", "clear"], help="Действие: create, verify, rollback, list, clear")
    p_cp.add_argument("name", nargs="?", help="Название контрольной точки")
    p_cp.add_argument("--targets", nargs="*", help="Целевые каталоги для снимка")
    p_cp.add_argument("--keep", type=int, default=5, help="Сколько последних снимков сохранить при очистке")

    # Eval-Driven Development (EDD) Framework
    p_eval = subparsers.add_parser("eval", help="Фреймворк Eval-Driven Development (метрики pass@1, pass@3, регрессионный контроль)")
    p_eval.add_argument("action", choices=["define", "check", "list"], help="Действие: define, check, list")
    p_eval.add_argument("feature", nargs="?", help="Название фичи или системы")
    p_eval.add_argument("--desc", default="", help="Описание требований")
    p_eval.add_argument("--domain", default="core", help="Домен системы")

    # Subagent Handoff Protocol
    p_hnd = subparsers.add_parser("handoff", help="Управление и валидация канонического протокола передачи задач между субагентами")
    p_hnd.add_argument("action", choices=["validate"], help="Действие: validate")
    p_hnd.add_argument("file", help="Путь к handoff markdown файлу")

    # Context Modes Switcher
    p_mode = subparsers.add_parser("mode", help="Управление пресетами поведения агента (dev, research, review)")
    p_mode.add_argument("action", nargs="?", default="get", choices=["get", "set", "show", "list"], help="Действие: get, set, show, list")
    p_mode.add_argument("target_mode", nargs="?", help="Целевой режим (dev, research, review)")

    # Safe Refactor-Cleaner & Dead Code Guard
    p_clean = subparsers.add_parser("clean", help="Безопасный аудит и очистка мёртвого кода с регистрацией в DELETION_LOG")
    p_clean.add_argument("action", nargs="?", default="audit", choices=["audit", "dry-run", "log"], help="Действие: audit, dry-run, log")
    p_clean.add_argument("--dir", help="Целевой подкаталог для сканирования")

    # Documentation & Runbook Synchronizer
    p_sdocs = subparsers.add_parser("sync-docs", help="Авто-генерация и синхронизация production ранбука RUNBOOK.md из кода ядра")
    p_sdocs.add_argument("--check", action="store_true", help="Проверить актуальность без перезаписи")

    # TDD Test Scaffold Generator
    p_tdd = subparsers.add_parser("tdd", help="Генератор скелетов модульных тестов (Python unittest / Swift XCTest)")
    p_tdd.add_argument("file", help="Исходный файл для генерации тестов (.py или .swift)")
    p_tdd.add_argument("--out", "-o", help="Кастомный путь сохранения теста")
    p_tdd.add_argument("--run", "-r", action="store_true", help="Мгновенный запуск созданного теста")

    # Security & OWASP Top-10 / Injection Scanner
    p_sec = subparsers.add_parser("sec-audit", help="Аудит безопасности, инъекций и векторов OWASP Top-10")
    p_sec.add_argument("path", nargs="?", default="and_os", help="Путь для сканирования (default: and_os)")

    # Visual Artifact on Failure Engine
    p_cap = subparsers.add_parser("capture-failure", help="Захват экранного снимка macOS и сетевых дампов при сбое")
    p_cap.add_argument("--reason", "-r", default="Manual capture or unhandled test failure", help="Причина сбоя")
    p_cap.add_argument("--cmd", "-c", default="", help="Команда, вызвавшая сбой")
    p_cap.add_argument("--json", action="store_true", help="Вывод в JSON")

    # DAG Phase Planner & Acceptance Criteria Engine
    p_dplan = subparsers.add_parser("dag-plan", help="Фазовый планировщик задач DAG и контроль критериев приемки (DoD)")
    p_dplan.add_argument("action", nargs="?", default="status", choices=["new", "check", "status"], help="Действие: new, check, status")
    p_dplan.add_argument("task_id", nargs="?", help="Идентификатор задачи")
    p_dplan.add_argument("--phases", "-p", default="", help="Фазы через запятую (для new)")
    # S-02 (25.11): the cmd code reads args.desc / args.done — neither was
    # declared, so `dag-plan new ... --desc` and `dag-plan check --done`
    # (both operator-workflow commands) crashed with AttributeError.
    p_dplan.add_argument("--desc", default="", help="Описание задачи (для new)")
    p_dplan.add_argument("--done", action="store_true", help="Контроль критериев готовности (для check)")
    # Reverse-Engineering Engine Dispatcher (REA)
    p_rev = subparsers.add_parser("reverse", help="Диспетчер декомпиляции и статического анализа бинарников и приложений (REA)")
    p_rev.add_argument("subaction", choices=["status", "analyze", "inspect", "search", "decompile", "check-update"], help="Команда: status, analyze, inspect, search, decompile, check-update")
    p_rev.add_argument("target", nargs="?", default="", help="Целевой файл или директория (Mach-O, ASAR, Electron, SQLite)")
    p_rev.add_argument("--pattern", "-p", default="", help="Шаблон поиска для search")
    p_rev.add_argument("--procedure", default="", help="Имя процедуры/функции для декомпиляции")
    p_rev.add_argument("--token-limit", type=int, default=2000, help="Окно токенов для не-JSON форматов (default: 2000; JSON ограничен probe-лимитами REA)")
    p_rev.add_argument("--format", default="json", choices=["json", "md", "yaml", "toon"], help="Формат вывода REA (default: json)")
    p_rev.add_argument("--json", action="store_true", help="Вывод в JSON")

    # Multi-Contour Vacancy & Market Radar
    p_vac = subparsers.add_parser("vacancy", help="Многоконтурный радар вакансий и B2B-лидов (operator, tabu, yulia)")
    p_vac.add_argument("--contour", "-c", choices=["operator", "tabu", "yulia"], required=True, help="Целевой контур")
    p_vac.add_argument("--confirm", action="store_true", help="Подтверждение фактического сетевого поиска")
    p_vac.add_argument("--dry-run", action="store_true", help="Запуск скоринга без записи карточек")

    p_sc = subparsers.add_parser("skill-count", help="SSoT-проектор счётчика активных скиллов (диск -> манифесты, идемпотентно)")
    p_sc.add_argument("--dry-run", action="store_true", help="Отчёт о расхождении без записи")
    p_sc.add_argument("--json", action="store_true", help="Машинный формат отчёта")

    p_hou = subparsers.add_parser("houdini", help="Houdini MCP bridge (fxhoudinimcp): status/check/call/sanitize/check-payload/capture/launch")
    p_hou.add_argument("extra_args", nargs=argparse.REMAINDER, help="Аргументы подкоманды houdini_bridge.py")

    p_fetch = subparsers.add_parser("fetch", help="SmartFetch: lightweight TLS web fetcher with HTML-to-Markdown cleanup")
    p_fetch.add_argument("extra_args", nargs=argparse.REMAINDER, help="Arguments for smart_fetch.py")

    p_weeek = subparsers.add_parser("weeek", help="Weeek one-way task sync and cache status")
    p_weeek.add_argument("extra_args", nargs=argparse.REMAINDER, help="Arguments for weeek_sync.py")

    args, unknown = parser.parse_known_args()
    if hasattr(args, "extra_args") and unknown:
        # passthrough commands (houdini & co.) own their trailing args
        args.extra_args.extend(unknown)
        unknown = []
    # S-01 (25.11): an unknown flag is a hard error, never a silent drop —
    # `vacuum --dry-runn` used to drop the SAFETY flag and run the real
    # deletion, exit 0. parser.error exits 2 with usage + the flag named.
    if unknown:
        parser.error(f"unknown arguments: {' '.join(unknown)}")





    if args.command in ("telemetry_sync", "health", "finance", "tasks", "vfs"):
        # S-12 (26.11): flag-building and execution live ONLY in
        # ServicesSubsystem — the monolith delegates (single source; both
        # dispatch paths observe identical behavior and exit codes).
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem(args.command)
        sys.exit(sub.execute(args) if sub else 1)
    elif args.command in ("find", "dep", "doc"):
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem(args.command)
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)

    elif args.command == "track":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("track")
        if sub:
            ret = sub.execute(args)
            if ret != 0:
                sys.exit(ret)
        else:
            print("Error: track subsystem failed to load", file=sys.stderr)
            sys.exit(1)

    elif args.command == "cg":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("cg")
        ret = sub.execute(args) if sub else 1
        if ret != 0:
            sys.exit(ret)
    elif args.command == "tools":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("tools")
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)
    elif args.command == "trash":
        target_path = os.path.abspath(args.target) if os.path.isabs(args.target) else os.path.join(VAULT_ROOT, args.target)
        # S-11 (25.11): vault containment — the trash channel is the
        # Vault's; relocating an out-of-Vault file through it is an
        # injection surface (prompt-injection -> trash /sensitive -> the
        # file leaves its protected zone).
        if os.path.commonpath([VAULT_ROOT, target_path]) != VAULT_ROOT:
            print(f"❌ Trash: источник вне Vault отклонён: {args.target}", file=sys.stderr)
            sys.exit(1)
        # K-H1 (13.12 kernel audit): the commonpath check above is LEXICAL
        # (abspath) — a symlink INSIDE the vault pointing OUTSIDE
        # (Nero/link -> ~/.ssh/id_rsa) passes it, then shutil.move relocates
        # the REAL out-of-vault file (the exact S-11 attack the lexical check
        # was meant to close). Mirror mcp_vault_guard._safe_resolve: realpath
        # BOTH sides and re-check containment (symlink-escape guard).
        _vault_real = os.path.realpath(VAULT_ROOT)
        _target_real = os.path.realpath(target_path)
        if _target_real != _vault_real and not _target_real.startswith(_vault_real + os.sep):
            print(f"❌ Trash: источник разрешается ВНЕ Vault (symlink escape) — отклонён: {args.target}", file=sys.stderr)
            sys.exit(1)
        if not os.path.exists(target_path):
            print(f"❌ Файл не найден: {args.target}", file=sys.stderr)
            sys.exit(1)
        # S-05c (26.11, core audit s2): file-only channel. S-11 closed
        # out-of-Vault injection and overwrite, but directories were still
        # accepted — `trash <dir>` relocated a whole zone into .trash
        # (reproduced 26.11). A directory, the Vault root, or .trash itself
        # is refused loud; only a regular file may be trashed.
        if not os.path.isfile(target_path):
            print(f"❌ Trash: канал принимает только файлы, директории отклонены: "
                  f"{args.target} — перемещение каталогов/зон через trash запрещено.",
                  file=sys.stderr)
            sys.exit(1)
        trash_dir = os.path.join(VAULT_ROOT, ".trash")
        os.makedirs(trash_dir, exist_ok=True)
        dst = os.path.join(trash_dir, os.path.basename(target_path))
        # S-11 (25.11): no silent overwrite — a basename collision used to
        # os.rename() over the first trashed copy (data loss inside the
        # 'safe' channel). A collision is a loud refusal, not a rename.
        if os.path.exists(dst):
            print(f"❌ Trash: в корзине уже есть файл с таким именем: {os.path.relpath(dst, VAULT_ROOT)} — "
                  f"перенесите его в архив, перезапись запрещена.", file=sys.stderr)
            sys.exit(1)
        import shutil
        shutil.move(target_path, dst)
        print(f"🗑️ Файл перемещен в безопасную корзину: {os.path.relpath(dst, VAULT_ROOT)}")
        auto_log_telemetry(f"Safe trash: {os.path.basename(target_path)}", skill="sys.trash")
    elif args.command == "learn":
        import importlib.util
        cl_path = os.path.join(AI_SCRIPT_DIR, "continuous_learner.py")
        spec = importlib.util.spec_from_file_location("continuous_learner", cl_path)
        cl_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cl_mod)

        custom_tags = [t.strip() for t in args.tags.split(",")] if args.tags else []
        res = cl_mod.record_learned_pattern(
            topic=args.topic,
            domain=args.domain,
            problem=args.problem,
            solution=args.solution,
            source="sys_cli_learn",
            tags=custom_tags
        )
        print(f"✅ Успешно зафиксирован инженерный опыт в AnD os:")
        print(f"   • Тема: {res['topic']}")
        print(f"   • Домен: {res['domain']}")
        print(f"   • Заметка в Vault: {res['note_path']}")
        print(f"   • Быстрая БЗ (quick_db): {'🟢 ОБНОВЛЕНА' if res.get('quick_db_updated') else '⚪ БЕЗ ИЗМЕНЕНИЙ'}")
        auto_log_telemetry(f"Learned pattern: {args.topic} ({args.domain})", skill="sys.learn")
    elif args.command == "compact":
        import importlib.util
        cbg_path = os.path.join(AI_SCRIPT_DIR, "context_budget_guard.py")
        spec = importlib.util.spec_from_file_location("context_budget_guard", cbg_path)
        cbg_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cbg_mod)

        if args.reset:
            r = cbg_mod.reset_session_counter()
            print("🔄 [ContextGuard] Счетчик вызовов сессии сброшен. Контекст очищен.")
        elif args.phase_check:
            curr_p, tgt_p = args.phase_check[0], args.phase_check[1]
            r = cbg_mod.evaluate_phase_transition(curr_p, tgt_p)
            print(f"🔍 [ContextGuard] Фазовый аудит: {curr_p} ➔ {tgt_p}")
            print(f"   • Действий в сессии: {r['tool_count']}")
            print(f"   • Требуется сжатие: {'⚠️ ДА' if r['needs_compaction'] else '🟢 НЕТ'}")
            print(f"   • Рекомендация: {r['recommendation']}")
        else: # default status
            r = cbg_mod.track_tool_invocation("status_check")
            print(f"📊 [ContextGuard] Сессия: {r['session_id']}")
            print(f"   • Всего инструментальных действий: {r['count']}")
            print(f"   • Статус бюджета: {'⚠️ РЕКОМЕНДУЕТСЯ /compact' if r['suggest_compact'] else '🟢 В ПРЕДЕЛАХ НОРМЫ'}")
            if r.get("reason"):
                print(f"   • Причина: {r['reason']}")
        auto_log_telemetry("Context budget audit", skill="sys.compact")
    elif args.command == "build-fix":
        import importlib.util
        br_path = os.path.join(AI_SCRIPT_DIR, "build_resolver.py")
        spec = importlib.util.spec_from_file_location("build_resolver", br_path)
        br_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(br_mod)

        rc = 0
        if args.verify:
            res = br_mod.verify_file_compilation(args.verify)
            print(f"🔧 [BuildResolver] Проверка компиляции: {args.verify}")
            print(f"   • Тип: {res.get('type')}")
            print(f"   • Статус: {'🟢 ВАЛИДЕН' if res.get('valid') else '🔴 ОШИБКА'}")
            if res.get("error"):
                print(f"   • Ошибка: {res['error']}", file=sys.stderr)
            # S-05b (26.11): an invalid file is a FAILED check, not a success.
            rc = 0 if res.get("valid") else 1
        elif args.file and args.old and args.new:
            res = br_mod.apply_minimal_fix(args.file, args.old, args.new)
            print(f"🔧 [BuildResolver] Применение Minimal Diff к: {args.file}")
            print(f"   • Статус: {res.get('status')}")
            print(f"   • Действие: {res.get('action')}")
            if res.get("compilation_verified"):
                print(f"   • Компиляция подтверждена: 🟢 ДА")
            if res.get("message"):
                print(f"   • Инфо: {res['message']}")
            rc = 0 if res.get("status") == "ok" else 1
        else:
            print("Использование: sys_cli.py build-fix --verify <file> ИЛИ --file <file> --old <old> --new <new>", file=sys.stderr)
            rc = 1
        auto_log_telemetry("Build error resolver", skill="sys.build-fix")
        sys.exit(rc)
    elif args.command == "video-harness":
        import importlib.util
        vh_path = os.path.join(AI_SCRIPT_DIR, "video_harness.py")
        spec = importlib.util.spec_from_file_location("video_harness", vh_path)
        vh_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vh_mod)

        rc = 0
        if args.check:
            pb = args.check[0]
            dp = args.check[1] if len(args.check) > 1 else None
            res = vh_mod.validate_shot_passes(pb, dp)
            print(f"🎬 [VideoHarness] Техническое ОТК шотного рендера:")
            print(f"   • Статус приемки: {'🟢 ACCEPTED' if res.get('passed') else '🔴 REJECTED'}")
            for c in res.get("checks", []):
                print(f"   • [OK] {c}")
            for err in res.get("errors", []):
                print(f"   • [FAIL] {err}", file=sys.stderr)
            # S-05b (26.11): REJECTED is a failure signal, not a green run.
            rc = 0 if res.get("passed") else 1
        else:
            print("Использование: sys_cli.py video-harness --check <playblast.mp4> [depth.mp4]", file=sys.stderr)
            rc = 1
        auto_log_telemetry("Video pass harness audit", skill="sys.video-harness")
        sys.exit(rc)
    elif args.command == "skeleton":
        import importlib.util
        sk_path = os.path.join(AI_SCRIPT_DIR, "project_skeleton.py")
        spec = importlib.util.spec_from_file_location("project_skeleton", sk_path)
        sk_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sk_mod)

        if args.ios:
            target_d, app_n = args.ios[0], args.ios[1]
            res = sk_mod.create_ios_game_skeleton(target_d, app_n)
            print(f"🎮 [Skeleton] Развернут эталонный каркас iOS игры '{res['app_name']}':")
            print(f"   • Директория: {res['target_dir']}")
            print(f"   • Файлов создано: {len(res['created_files'])}")
            print(f"   • Манифест: {res['meta_file']}")
        else:
            print("Использование: sys_cli.py skeleton --ios <dir> <app_name>")
            # M-8 (13.12 kernel audit, Rule #61): a usage error printed
            # help and fell through to exit 0 — a false success for a
            # command that did nothing. Exit 2 (consistent with M-3).
            auto_log_telemetry("Project skeleton usage error (no scaffold)", skill="sys.skeleton")
            sys.exit(2)
        auto_log_telemetry("Project skeleton scaffolding", skill="sys.skeleton")
    elif args.command == "codemap":
        import importlib.util
        cm_path = os.path.join(AI_SCRIPT_DIR, "codemap_engine.py")
        spec = importlib.util.spec_from_file_location("codemap_engine", cm_path)
        cm_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cm_mod)

        title = args.title or os.path.basename(args.dir)
        codemap_md = cm_mod.generate_codemap(args.dir, title)
        print(codemap_md)
        auto_log_telemetry(f"Codemap generated for {title}", skill="sys.codemap")
    elif args.command == "statusline":
        import importlib.util
        sl_path = os.path.join(AI_SCRIPT_DIR, "statusline.py")
        spec = importlib.util.spec_from_file_location("statusline", sl_path)
        sl_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sl_mod)

        print(sl_mod.format_statusline(color=not args.no_color))
        auto_log_telemetry("Statusline beacon output", skill="sys.statusline")
    elif args.command == "rules":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("rules")
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)
    elif args.command == "hooks":
        # Governance Gate Audit (reworked 21.11, audit R-LLM-OBS): the
        # canonical mechanical gate for Rule #19 is the OpenCode native
        # `permissions` array. A gate is ACTIVE only when the rules are
        # actually registered in the config — file existence alone is
        # explicitly NOT sufficient (the old audit printed false green).
        import json as _json
        # W-PATH-AUDIT-1211 R-EN3: derive the gate set from the canonical
        # islands_registry.json SSoT — the hardcoded 9-island tuple missed
        # CG_core+Tags (audit counted 36/44 island-ask rules; deleting those
        # 8 would have kept the audit green). Fallback = static 11-tuple.
        GATE_ISLANDS_FALLBACK = ("Nero", "Product", "Story", "Ta-Bu", "Book",
                                 "Clippings", "Industry", "Tasks", "Studio",
                                 "CG_core", "Tags")
        try:
            with open(os.path.join(VAULT_ROOT, "and_os", "etc",
                                   "islands_registry.json"),
                      encoding="utf-8") as _reg_fh:
                _reg = _json.load(_reg_fh)
            _protected = tuple(i["dir"] for i in _reg.get("islands", [])
                               if isinstance(i, dict)
                               and i.get("guard_intent") == "protected")
            GATE_ISLANDS = _protected or GATE_ISLANDS_FALLBACK
        except (OSError, ValueError, KeyError, TypeError):
            GATE_ISLANDS = GATE_ISLANDS_FALLBACK
        oc_global = OPENCODE_GLOBAL_CONFIG
        oc_home = OPENCODE_HOME_CONFIG

        def _gate_rules(path):
            """Return (island_ask_count, deny_count, error_or_None)."""
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    cfg = _json.load(fh)
            except OSError as err:
                return 0, 0, f"unreadable: {err}"
            except ValueError as err:
                return 0, 0, f"invalid JSON: {err}"
            perms = cfg.get("permissions")
            if not isinstance(perms, list):
                return 0, 0, "no 'permissions' array"
            asks = 0
            denies = 0
            for rule in perms:
                if not isinstance(rule, dict):
                    continue
                if rule.get("action") != "edit":
                    continue
                top = os.path.basename(
                    str(rule.get("resource", "")).split("*")[0].rstrip("/"))
                if rule.get("effect") == "ask" and top in GATE_ISLANDS:
                    asks += 1
                elif rule.get("effect") == "deny":
                    denies += 1
            return asks, denies, None

        g_asks, g_denies, g_err = _gate_rules(oc_global)
        h_asks, h_denies, h_err = _gate_rules(oc_home)
        gate_active = g_asks >= len(GATE_ISLANDS)

        # P1-2 (22.11 deep audit): the JSON arrays above are blind to the
        # sqlite `permission` table, where an 'Always allow' `edit *` grant
        # silently disables the ASK gate project-wide. Query it (read-only)
        # and demote the gate if a broad edit grant is present (false-green fix).
        oc_edit_bypass = oc_permission_table_edit_bypass()
        if oc_edit_bypass:
            gate_active = False

        # Legacy Gemini PreToolUse hook: retired for OpenCode (21.11),
        # reported as-is for the record (no false green either way).
        gemini_hooks = os.path.join(GEMINI_CONFIG_DIR, "hooks.json")
        gemini_state = "🔴 MISSING (file absent)"
        gh = None
        try:
            with open(gemini_hooks, "r", encoding="utf-8") as fh:
                gh = _json.load(fh)
        except (OSError, ValueError):
            # Retired legacy file (21.11): absence/corruption is the expected
            # state and is itself the reported result (see gemini_state).
            gh = None
        if gh is not None:
            entry = gh.get("vault-guard-gate")
            if not isinstance(entry, dict):
                gemini_state = "🔴 MISSING (no vault-guard-gate entry)"
            elif not entry.get("enabled"):
                gemini_state = "🔴 DISABLED"
            elif "vault_guard_hook.py" in _json.dumps(entry):
                gemini_state = "🟢 REGISTERED+ACTIVE"
            else:
                gemini_state = "🟠 ENABLED but re-pointed (wrong script)"
        session_gate = os.path.join(AI_SCRIPT_DIR, "session_gate.py")
        sg_ok = os.path.exists(session_gate) and os.access(session_gate, os.X_OK)

        print("┌─────────────────────────────────────────────────────────────┐")
        print("│  ⚡ AnD os v1.10.0 Hardware Lifecycle Hooks Status          │")
        print("├─────────────────────────────────────────────────────────────┤")
        print(f"│  1. OpenCode native gate (Rule #19)")
        print(f"│     • Status          : {'🟢 ACTIVE' if gate_active else '🔴 INACTIVE'}")
        print(f"│     • Global config   : {g_asks} island-ask + {g_denies} deny rules"
              + (f"  ({g_err})" if g_err else ""))
        print(f"│     • Home config     : {h_asks} island-ask + {h_denies} deny rules"
              + (f"  ({h_err})" if h_err else ""))
        print("│     • Permission table: "
              + ("⚠️ EDIT BYPASS (" + ", ".join(g[2] for g in oc_edit_bypass) + ")"
                 if oc_edit_bypass else "🟢 no wildcard `edit` grants"))
        print("├─────────────────────────────────────────────────────────────┤")
        print(f"│  2. SessionStart hook (session_gate.py)")
        print(f"│     • Present/executable : {'🟢 YES' if sg_ok else '🔴 NO'}")
        print(f"│  3. Gemini legacy gate (retired 21.11) : {gemini_state}")
        print("├─────────────────────────────────────────────────────────────┤")
        if oc_edit_bypass:
            overall = "🔴 BYPASSED (permission-table `edit *` grant nullifies island asks)"
        else:
            overall = "🟢 ENFORCED" if gate_active else "🔴 NOT ENFORCED (prompt-only)"
        print(f"│  Overall Rule #19 mechanical gate : {overall}")
        print("└─────────────────────────────────────────────────────────────┘")
        # M-5 (13.12 kernel audit): the verify/test aliases ran the SAME
        # static audit as status — say so explicitly instead of letting
        # the action name imply an active probe that never happened.
        if args.action in ("verify", "test"):
            print(f"[hooks:{args.action}] Примечание: выполнить активное пробирование хуков нельзя — "
                  f"выполнен тот же статический аудит, что и 'status' (документированное ограничение).")
        auto_log_telemetry(f"Hooks audit action: {args.action}", skill="sys.hooks")
        sys.exit(0 if gate_active else 1)
    elif args.command == "verify":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("verify")
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)
    elif args.command in ("release", "checkpoint", "handoff", "mode", "clean", "sync-docs"):
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem(args.command)
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)
    elif args.command == "capture-failure":
        flags = ["--reason", args.reason]
        if args.cmd:
            flags.extend(["--cmd", args.cmd])
        if args.json:
            flags.append("--json")
        sys.exit(run_child("artifact_capture.py", flags,
                           telemetry_task="Failure artifact capture",
                           telemetry_skill="sys.capture"))
    elif args.command == "dag-plan":
        flags = [args.action]
        if args.task_id:
            flags.append(args.task_id)
        if args.action == "new":
            if args.phases:
                flags.extend(["--phases", args.phases])
            if args.desc:
                flags.extend(["--desc", args.desc])
        elif args.action == "check" and args.done:
            flags.append("--done")
        sys.exit(run_child("dag_planner.py", flags,
                           telemetry_task=f"DAG planner {args.action}",
                           telemetry_skill="sys.dag-plan"))
    elif args.command == "register-skill":




        flags = ["new-skill", "--name", args.name, "--desc", args.desc, "--domain", args.domain]
        if args.tags:
            flags.extend(["--tags", args.tags])
        sys.exit(run_child("register_component.py", flags,
                           telemetry_task=f"Register skill: {args.name}",
                           telemetry_skill="sys.register"))
    elif args.command == "register-module":
        flags = ["new-module", "--hub", args.hub, "--name", args.name, "--src", args.src, "--role", args.role]
        if args.commands:
            flags.extend(["--commands", args.commands])
        sys.exit(run_child("register_component.py", flags,
                           telemetry_task=f"Register module: {args.name} -> {args.hub}",
                           telemetry_skill="sys.register"))
    elif args.command == "register-knowledge":
        cl_args = ["register-knowledge", "--title", args.title]
        if args.author:
            cl_args.extend(["--author", args.author])
        if args.category:
            cl_args.extend(["--category", args.category])
        if args.island:
            cl_args.extend(["--island", args.island])
        if args.essence:
            cl_args.extend(["--essence", args.essence])
        if args.for_whom:
            cl_args.extend(["--for-whom", args.for_whom])
        if args.competence:
            cl_args.extend(["--competence", args.competence])
        if args.skill:
            cl_args.extend(["--skill", args.skill])
        if args.tasks:
            cl_args.extend(["--tasks", args.tasks])
        if args.tags:
            cl_args.extend(["--tags", args.tags])
        if args.content:
            cl_args.extend(["--content", args.content])
        if args.checklist:
            cl_args.extend(["--checklist", args.checklist])
        sys.exit(run_child("closed_loop.py", cl_args,
                           telemetry_task=f"Register knowledge: {args.title}",
                           telemetry_skill="sys.register_knowledge"))
    elif args.command == "register-health":
        cl_args = [
            "register-health",
            "--patient", args.patient,
            "--type", args.type,
            "--date", args.date,
            "--name", args.name
        ]
        if args.key:
            cl_args.extend(["--key", args.key])
        if args.value:
            cl_args.extend(["--value", str(args.value)])
        if args.unit:
            cl_args.extend(["--unit", args.unit])
        if args.ref_low:
            cl_args.extend(["--ref-low", str(args.ref_low)])
        if args.ref_high:
            cl_args.extend(["--ref-high", str(args.ref_high)])
        if args.lab:
            cl_args.extend(["--lab", args.lab])
        if args.specialty:
            cl_args.extend(["--specialty", args.specialty])
        if args.icd10:
            cl_args.extend(["--icd10", args.icd10])
        if args.recommendations:
            cl_args.extend(["--recommendations", args.recommendations])
        if args.source:
            cl_args.extend(["--source", args.source])
        sys.exit(run_child("closed_loop.py", cl_args,
                           telemetry_task=f"Register health: {args.patient} | {args.name}",
                           telemetry_skill="sys.register_health"))
    elif args.command == "register-finance":
        cl_args = [
            "register-finance",
            "--account", args.account,
            "--type", args.type,
            "--total", str(args.total)
        ]
        if args.pnl_rub:
            cl_args.extend(["--pnl-rub", str(args.pnl_rub)])
        if args.pnl_pct:
            cl_args.extend(["--pnl-pct", str(args.pnl_pct)])
        if args.cash:
            cl_args.extend(["--cash", str(args.cash)])
        if args.flow:
            cl_args.extend(["--flow", args.flow])
        if args.ticker:
            cl_args.extend(["--ticker", args.ticker])
        if args.date:
            cl_args.extend(["--date", args.date])
        if args.note:
            cl_args.extend(["--note", args.note])
        if args.source:
            cl_args.extend(["--source", args.source])
        sys.exit(run_child("closed_loop.py", cl_args,
                           telemetry_task=f"Register finance: {args.account} [{args.type}]",
                           telemetry_skill="sys.register_finance"))
    elif args.command == "register-task":
        cl_args = [
            "register-task",
            "--project", args.project,
            "--title", args.title
        ]
        if args.subtasks:
            cl_args.extend(["--subtasks", args.subtasks])
        if args.priority:
            cl_args.extend(["--priority", args.priority])
        if args.due:
            cl_args.extend(["--due", args.due])
        if args.section:
            cl_args.extend(["--section", args.section])
        sys.exit(run_child("closed_loop.py", cl_args,
                           telemetry_task=f"Register task: [{args.project}] {args.title}",
                           telemetry_skill="sys.register_task"))
    elif args.command == "closed-loop":
        sys.exit(run_child("closed_loop.py", args.cl_args,
                           telemetry_task="closed-loop execution",
                           telemetry_skill="sys.closed_loop"))
    elif args.command == "taskverify":
        sys.exit(run_child("task_verify_cli.py", args.tv_args,
                           telemetry_task="R3 task verify contract operation",
                           telemetry_skill="sys.taskverify"))
    elif args.command == "memory":
        if args.memory_verb == "canary":
            from and_os.bin.memory_canary import run_memory_canary
            canary = run_memory_canary(keep=getattr(args, "keep", False))
            print(json.dumps(canary, ensure_ascii=False, indent=2))
            auto_log_telemetry(f"Memory canary: {canary['status']} (rank={canary.get('rank')})",
                               skill="sys.memory")
            sys.exit(0 if canary["status"] == "pass" else 1)
    elif args.command == "dream":
        from and_os.bin.memory_dream import run_dream
        dream = run_dream(apply=getattr(args, "apply", False),
                          domain=getattr(args, "domain", None),
                          cap=getattr(args, "cap", 200))
        print(json.dumps(dream, ensure_ascii=False, indent=2))
        auto_log_telemetry(
            f"Memory dream ({dream['mode']}): {dream['status']} "
            f"(merged={dream['consolidate']['removed_entries']}, "
            f"evicted={dream['prune']['evicted']})",
            skill="sys.dream")
        sys.exit(0 if dream["status"] == "ok" else 1)
    elif args.command == "routing":
        from and_os.bin.routing_roi import log_decision, report as routing_report
        if args.routing_action == "log":
            row = log_decision(args.skill, args.outcome, args.note, args.session)
            print(json.dumps(row, ensure_ascii=False))
        else:
            print(json.dumps(routing_report(args.days), ensure_ascii=False, indent=2))
    elif args.command == "app":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_app  # S-12 (26.11)
        sys.exit(cmd_app(args))
    elif args.command == "pack":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("pack")
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)
    elif args.command == "skills":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_skills  # S-12 (26.11)
        sys.exit(cmd_skills(args))
    elif args.command == "skill":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_skill  # S-12 (26.11)
        sys.exit(cmd_skill(args))
    elif args.command == "daemon":
        sys.exit(cmd_daemon(args))
    elif args.command == "islands":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_islands  # S-12 (26.11)
        cmd_islands(args)
    elif args.command in ("status", "boot", "proc", "snapshot", "notify", "env", "vacuum"):
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem(args.command)
        if sub:
            ret = sub.execute(args)
            if ret != 0:
                sys.exit(ret)
        else:
            print(f"Error: subsystem for {args.command} failed to load", file=sys.stderr)
            sys.exit(1)
    elif args.command == "comfy":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("comfy")
        ret = sub.execute(args) if sub else 1
        if ret != 0:
            sys.exit(ret)
    elif args.command == "top":
        sys.exit(cmd_top(args))
    elif args.command == "terminal":
        sys.exit(cmd_terminal(args))
    elif args.command == "event":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_event  # S-12 (26.11)
        sys.exit(cmd_event(args))
    elif args.command == "project":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_project  # S-12 (26.11)
        sys.exit(cmd_project(args))
    elif args.command in ("context", "route", "relate", "asset", "plan"):
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem(args.command)
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)
    elif args.command == "deconstruct":
        sys.exit(cmd_deconstruct(args))
    elif args.command == "postmortem":
        sys.exit(cmd_postmortem(args))
    elif args.command == "contract":
        sys.exit(cmd_contract(args))
    elif args.command == "bible":
        sys.exit(cmd_bible(args))
    elif args.command in ("animatic", "hybrid-render", "consistency", "conform", "montage"):
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem(args.command)
        ret = sub.execute(args) if sub else 1
        if ret != 0:
            sys.exit(ret)
    elif args.command == "links":
        from and_os.bin.cli_subsystems import get_subsystem
        sub = get_subsystem("links")
        ret = sub.execute(args) if sub else 1
        sys.exit(ret)
    elif args.command == "preflight":
        sys.exit(cmd_preflight(args))
    elif args.command == "init":
        sys.exit(cmd_init(args))
    elif args.command == "audit":
        cmd_audit(args)
    elif args.command == "sync":
        sys.exit(cmd_sync(args))
    elif args.command == "state":
        sys.exit(cmd_state(args))
    elif args.command == "chunk":
        sys.exit(cmd_chunk(args))
    elif args.command == "taskdb":
        sys.exit(cmd_taskdb(args))
    elif args.command == "backup":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_backup  # S-12 (26.11)
        sys.exit(cmd_backup(args))
    elif args.command == "vault":
        cmd_vault(args)
    elif args.command == "toolchain":
        from and_os.bin.cli_subsystems.cmd_hub import cmd_toolchain  # S-12 (26.11)
        cmd_toolchain(args)
    elif args.command == "vacancy":
        v_args = ["--contour", args.contour]
        if args.confirm:
            v_args.append("--confirm")
        if args.dry_run:
            v_args.append("--dry-run")
        sys.exit(run_child("career_radar.py", v_args,
                           telemetry_task=f"Vacancy scan contour: {args.contour}",
                           telemetry_skill="career-radar"))
    elif args.command == "skill-count":
        sc_args = []
        if args.dry_run:
            sc_args.append("--dry-run")
        if args.json:
            sc_args.append("--json")
        sys.exit(run_child("skill_count_projector.py", sc_args,
                           telemetry_task="Skill count SSoT projection",
                           telemetry_skill="skill-count", no_bytecode=True))
    elif args.command == "houdini":
        hou_args = list(getattr(args, "extra_args", []) or [])
        sys.exit(run_child("houdini_bridge.py", hou_args,
                           telemetry_task=f"Houdini bridge: {hou_args[0] if hou_args else 'status'}",
                           telemetry_skill="houdini-bridge", no_bytecode=True))
    elif args.command == "fetch":
        fetch_args = list(getattr(args, "extra_args", []) or [])
        target_script = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "lib", "net", "smart_fetch.py")
        sys.exit(subprocess.call([sys.executable, "-B", target_script] + fetch_args))
    elif args.command == "weeek":
        weeek_args = list(getattr(args, "extra_args", []) or [])
        target_script = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "lib", "tasks", "weeek_sync.py")
        sys.exit(subprocess.call([sys.executable, "-B", target_script] + weeek_args))
    elif args.command == "reverse":
        from and_os.lib.rea_engine import REAEngine
        engine = REAEngine(token_limit=args.token_limit)

        def _emit(payload):
            """JSON payloads pretty-printed; text formats (md/yaml/toon) as-is."""
            if isinstance(payload, str):
                print(payload)
            else:
                print(json.dumps(payload, indent=2, ensure_ascii=False))

        def _check_engine(res):
            """S-05b (26.11): an engine error payload is a failed command,
            never a green run (missing target, timeout, node absent)."""
            if isinstance(res, dict) and res.get("success") is False:
                print(f"❌ REA Engine error: {res.get('error')}", file=sys.stderr)
                sys.exit(1)

        if args.subaction == "status":
            st = engine.status()
            if args.json:
                print(json.dumps(st, indent=2, ensure_ascii=False))
            else:
                icon = "🟢" if st.get("healthy") else "🔴"
                print(f"{icon} REA Engine: {st.get('engine_version', 'unknown')} | Node: {st.get('node_path')} | Token window: {st.get('token_limit')} tokens (md/yaml/toon; JSON bounded by REA probe limits)")
        elif args.subaction == "check-update":
            upd = engine.check_update()
            # S-05b (26.11): a failed npm probe must not print "up-to-date".
            if isinstance(upd, dict) and upd.get("success") is False:
                print(f"❌ REA update check failed: {upd.get('error')}", file=sys.stderr)
                sys.exit(1)
            if args.json:
                print(json.dumps(upd, indent=2, ensure_ascii=False))
            else:
                if upd.get("update_available"):
                    print(f"🟡 REA Update available: {upd.get('current_pinned')} -> {upd.get('upstream_latest')}")
                else:
                    print(f"🟢 REA is up-to-date (v{upd.get('current_pinned')})")
        elif args.subaction == "analyze":
            if not args.target:
                print("❌ Error: Target path required for analyze", file=sys.stderr)
                sys.exit(1)
            res = engine.analyze_target(args.target, fmt=args.format)
            _check_engine(res)
            _emit(res.get("data", res))
        elif args.subaction == "inspect":
            if not args.target:
                print("❌ Error: Target path required for inspect", file=sys.stderr)
                sys.exit(1)
            res = engine.inspect_target(args.target, fmt=args.format)
            _check_engine(res)
            _emit(res.get("data", res))
        elif args.subaction == "search":
            if not args.target or not args.pattern:
                print("❌ Error: Both target path and --pattern required for search", file=sys.stderr)
                sys.exit(1)
            res = engine.search_symbols(args.target, args.pattern, fmt=args.format)
            _check_engine(res)
            _emit(res.get("data", res))
        elif args.subaction == "decompile":
            if not args.target or not args.procedure:
                print("❌ Error: Both target path and --procedure required for decompile", file=sys.stderr)
                sys.exit(1)
            res = engine.decompile_procedure(args.target, args.procedure, fmt=args.format)
            _check_engine(res)
            _emit(res.get("data", res))
    else:
        parser.print_help()
        # M-3 (13.12 kernel audit, Rule #61): reaching this else WITH a
        # command specified means the command has a parser but NO monolithic
        # handler (the dead-command class: eval/tdd/sec-audit/bootstrap in
        # fallback mode) — print_help + exit 0 was a FALSE SUCCESS (a
        # security scanner invoked via the fallback "succeeded" while doing
        # nothing). Exit 2 for a specified-but-unhandled command; bare help
        # (no command) stays exit 0.
        if getattr(args, "command", None):
            sys.exit(2)

if __name__ == "__main__":
    main()
