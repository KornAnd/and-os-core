"""Shared command handlers for the modular CLI (subsystem side).

S-12 (26.11, deep audit 25.11): these 8 handlers used to live in the
sys_cli monolith, and cli_subsystems/sys_services.py lazy-imported them
FROM the monolith — a subsystem -> monolith dependency inversion (the
fast path depending on the fallback). They now live on the subsystem
side and depend on cli_subsystems.base only; both dispatch paths import
from here, so the allowed import direction is one-way
(monolith -> cli_subsystems).

Move discipline: bodies are verbatim; the only additions are the module
imports and the PULSAR_ROOT/XCODE_ROOT env-override constants (identical
pattern to the monolith's, so `sys_cli islands` output is unchanged).
"""

import os
import subprocess
import sys
import json
import socket
import time
from typing import Any

from and_os.bin.cli_subsystems.base import (
    VAULT_ROOT,
    _await_service_settle,
    _require_binary,
    auto_log_telemetry,
    run_script,
)

PULSAR_ROOT = os.getenv("PULSAR_ROOT", os.path.expanduser("./pulsar"))
XCODE_ROOT = os.getenv("XCODE_ROOT", os.path.expanduser("./xcode"))


def cmd_project(args: Any) -> int:
    sub = getattr(args, "subaction", "list")
    if sub in ["pulsar", "xcode"]:
        flags = [sub]
        if getattr(args, "scan", False):
            flags.append("--scan")
        if getattr(args, "sync", False):
            flags.append("--sync")
        if getattr(args, "name", None):
            flags.extend(["--name", args.name])
        if getattr(args, "desc", None):
            flags.extend(["--desc", args.desc])
        if sub == "pulsar":
            if getattr(args, "category", None):
                flags.extend(["--category", args.category])
            if getattr(args, "port", None):
                flags.extend(["--port", str(args.port)])
            if getattr(args, "repo", None):
                flags.extend(["--repo", args.repo])
        elif sub == "xcode":
            if getattr(args, "type", None):
                flags.extend(["--type", args.type])
            if getattr(args, "source", None):
                flags.extend(["--source", args.source])
        if getattr(args, "status", None):
            flags.extend(["--status", args.status])
        if getattr(args, "tags", None):
            flags.extend(["--tags", args.tags])
        res = run_script("project_manager.py", flags)
        print(res.get("stdout", ""), end="")
        if res.get("stderr"):
            print(res["stderr"], file=sys.stderr)
        auto_log_telemetry(f"Project action: {args.subaction}", skill="sys.project")
        return res.get("returncode", 0)
    else:

        res = run_script("project_registry.py", [])
        print(res["stdout"])
        if res.get("stderr"):
            print(res["stderr"], file=sys.stderr)
        auto_log_telemetry("Project registry", skill="sys.project")
        return res.get("returncode", 0)

def cmd_app(args: Any) -> int:
    flags = []
    if args.blueprint:
        flags.extend(["blueprint", "--id", args.blueprint])
    else:
        flags.append("status")
    res = run_script("app_bridge.py", flags)
    print(res["stdout"])
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("App bridge query", skill="sys.app")
    return res.get("returncode", 0)

def cmd_skills(args: Any) -> int:
    # External Skills Gateway routing
    if getattr(args, "search", None):
        gateway_script = os.path.join(VAULT_ROOT, "and_os/lib/skills/external-skills-gateway/scripts/skills_gateway.py")
        res = subprocess.run([sys.executable, gateway_script, "search", args.search])
        auto_log_telemetry(f"Skills Gateway search: {args.search}", skill="sys.skills-gateway")
        return res.returncode
    if getattr(args, "inspect", None):
        gateway_script = os.path.join(VAULT_ROOT, "and_os/lib/skills/external-skills-gateway/scripts/skills_gateway.py")
        res = subprocess.run([sys.executable, gateway_script, "inspect", args.inspect])
        auto_log_telemetry(f"Skills Gateway inspect: {args.inspect}", skill="sys.skills-gateway")
        return res.returncode

    flags = []
    if getattr(args, "probe", False):
        flags.append("--probe")
    if getattr(args, "json", False):
        flags.append("--json")
    if getattr(args, "dormancy", False):
        res = run_script("skill_dormancy_checker.py", [])
    else:
        res = run_script("sos_auditor.py", flags)
    print(res.get("stdout", ""), end="")
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry("Skills stack parallel audit", skill="sys.skills")
    return res.get("returncode", 0)

def cmd_skill(args: Any) -> int:
    # Route meta-actions (create, lint, verify) to skill-creator engine
    if args.skill_action in ["lint", "verify"]:
        s_name = getattr(args, "skill_name", None)
        val_script = os.path.join(VAULT_ROOT, "and_os/lib/skills/skill-creator/scripts/validate_skill.py")
        hyg_script = os.path.join(VAULT_ROOT, "and_os/lib/skills/skill-creator/scripts/check_code_hygiene.py")
        
        if not s_name or s_name in ["--all", "all"]:
            res1 = subprocess.run([sys.executable, val_script, "--all"], capture_output=True, text=True)
            print(res1.stdout, end="")
            if res1.stderr:
                print(res1.stderr, file=sys.stderr, end="")
            auto_log_telemetry("Full skill stack ABI lint", skill="sys.skill-creator")
            return res1.returncode

        skill_dir = os.path.join(VAULT_ROOT, "and_os/lib/skills", s_name)
        res1 = subprocess.run([sys.executable, val_script, skill_dir], capture_output=True, text=True)
        print(res1.stdout, end="")
        if res1.stderr:
            print(res1.stderr, file=sys.stderr, end="")
            
        res2 = subprocess.run([sys.executable, hyg_script, skill_dir], capture_output=True, text=True)
        print(res2.stdout, end="")
        if res2.stderr:
            print(res2.stderr, file=sys.stderr, end="")
        auto_log_telemetry(f"Skill lint: {s_name}", skill="sys.skill-creator")
        return max(res1.returncode, res2.returncode)

    flags = [args.skill_action]
    if getattr(args, "skill_name", None):
        flags.append(args.skill_name)
    if getattr(args, "consumer", None):
        flags.append(args.consumer)
    if getattr(args, "topic", None):
        flags.extend(["--topic", args.topic])
    if getattr(args, "list", False):
        flags.append("--list")
    if getattr(args, "json", False):
        flags.append("--json")
    if getattr(args, "extra_args", None):
        flags.extend(args.extra_args)
    res = run_script("skill_bus.py", flags)
    if "stdout" in res:
        print(res["stdout"], end="")
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr, end="")
    # 18.11 R8 (F8): attribute the real skill — the old hardcoded
    # "sys.skill_bus" token made 100% of bus-routed runs unattributable
    # in the Rule #18 governance report.
    skill_token = (getattr(args, "skill_name", None)
                   or getattr(args, "consumer", None)
                   or "sys.skill_bus")
    auto_log_telemetry(f"Skill bus {args.skill_action}: {getattr(args, 'skill_name', '')}", skill=skill_token)
    return res.get("returncode", 0)


SUPERVISOR_PLIST = "com.and_os.core_supervisor"
LAUNCH_AGENTS_DIR = os.path.expanduser("~/Library/LaunchAgents")


def _supervisor_socket_candidates():
    """27.11: the supervisor IPC socket search order (extracted as an
    injectable seam for the start/stop dispatch tests)."""
    return [
        os.path.expanduser("~/.and_os/var/run/supervisor.sock"),
        os.path.join(VAULT_ROOT, "and_os", "var", "run", "supervisor.sock"),
    ]


def _attempt_supervisor_connect(path: str) -> "socket.socket":
    """F-L3-2 (27.11): a single AF_UNIX connect attempt to the supervisor IPC
    socket. Extracted as an injectable seam so the retry policy is testable
    without a live supervisor. Raises OSError (e.g. ECONNREFUSED) when the
    connect is refused."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5.0)
    s.connect(path)
    return s


def _connect_supervisor(path: str, attempts: int = 3, delay: float = 0.25):
    """F-L3-2 (27.11, C5 live case): connect to the supervisor IPC socket with
    a bounded retry for TRANSIENT refusals. A backlog overflow or a mid-restart
    window refuses a connect while the supervisor is still alive — the old
    code read one refusal as "supervisor dead" and fell straight to a
    kickstart -k, flapping the mesh and killing the in-flight spawn. Returns
    the connected socket, or None when persistently unreachable (the caller
    then applies the action-specific honest fallback)."""
    last_err = None
    for _ in range(max(1, attempts)):
        try:
            return _attempt_supervisor_connect(path)
        except OSError as err:
            last_err = err
            time.sleep(delay)
    if last_err is not None:
        sys.stderr.write(
            f"[sys_daemon] Notice: the supervisor socket was unreachable "
            f"after {attempts} attempts: {last_err}\n")
    return None


def _recv_full(sock, timeout: float = 5.0) -> bytes:
    """Drain the IPC response until EOF (M-K9/A-F15, audit 13.14).

    A single recv(65536) is the exact truncation class
    and_supervisor.query_supervisor documents and fixes with a
    drain-until-EOF loop: the transport may fragment any payload and a
    fixed buffer only defers the cliff (STATUS is 4.5KB today, growing
    with the mesh). The supervisor-side client (:752-772) is the
    reference implementation — now shared by the CLI consumer. The
    server closes the connection after sendall, so EOF terminates the
    drain; the timeout is a safety net, never a silent partial read.
    """
    sock.settimeout(timeout)
    chunks = []
    while True:
        try:
            chunk = sock.recv(65536)
        except (socket.timeout, TimeoutError):
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def cmd_daemon(args: Any) -> int:
    """The single canonical daemon handler (S-12-audit, 26.11 core audit s3).

    Consumed by ServicesSubsystem (fast path) and the monolith fallback
    alike — one implementation, no divergence. The legacy monolith copy
    truncated the 4471-byte supervisor STATUS payload at recv(4096) (a
    guaranteed JSONDecodeError) and fell back to a stale 2-service
    launchctl grid while the supervisor was healthy.

    Supervisor IPC first (STATUS | RESTART [id] | TRIGGER <id>, the full
    payload drained at 65536); honest fallbacks second: the state-file
    grid on status (MR-11) and the real supervisor-plist kickstart on
    restart (S-16, 25.11: the com.pulsar.* gantt plists were removed, the
    only real LaunchAgent is the supervisor itself).
    """
    target_name = getattr(args, "pos_target", "") or getattr(args, "target", "")
    timeout = getattr(args, "timeout", 600.0)
    # A-F16 (audit 13.14): iterate ALL existing candidates through the
    # retry ladder — the first-existing candidate that refuses connects
    # used to strand the CLI on a dead path.
    sock_candidates = [p for p in _supervisor_socket_candidates()
                       if os.path.exists(p)]

    sup_connected = False
    if sock_candidates:
        try:
            # F-L3-2 (27.11, C5): a bounded connect retry for transient
            # refusals (backlog overflow / a mid-restart window) — the old
            # single connect misread one refusal as "supervisor dead" and fell
            # straight to a kickstart -k, flapping the mesh and killing the
            # in-flight spawn. A persistent unreachability raises so the
            # action-specific honest fallback runs below.
            s_sock = None
            for _cand in sock_candidates:
                s_sock = _connect_supervisor(_cand)
                if s_sock is not None:
                    break
            if s_sock is None:
                raise OSError("supervisor socket unreachable after retries "
                              "on all candidates")
            # H-4 (audit 13.14): from here on, a timeout means BUSY — not
            # dead. The except path below reserves the kickstart fallback
            # for connect-refused only.
            sup_connected = True
            # The supervisor IPC speaks the plain-text protocol
            # (and_supervisor._dispatch_ipc_command): STATUS | RESTART [id] | TRIGGER <id>
            if args.action == "trigger":
                if not target_name:
                    s_sock.close()
                    sys.stderr.write("[sys_daemon] Error: trigger requires the service id (e.g. vault_backup)\n")
                    return 2
                # Trigger moment BEFORE the wire send: the settle
                # state must be strictly newer than this instant.
                trigger_time_str = time.strftime("%Y-%m-%d %H:%M:%S")
                s_sock.sendall(f"TRIGGER {target_name}".encode("utf-8"))
                data = _recv_full(s_sock)
                resp = json.loads(data.decode("utf-8"))
                s_sock.close()
                if resp.get("result") == "NOT_FOUND":
                    sys.stderr.write(f"[sys_daemon] Error: unknown service '{target_name}'\n")
                    return 1
                if resp.get("result") == "REFUSED":
                    # M-S3 (audit 13.14): residents refuse TRIGGER —
                    # surface the actionable error instead of hanging the
                    # settle-wait for 600s.
                    sys.stderr.write(
                        f"[sys_daemon] Error: {resp.get('error')}\n")
                    auto_log_telemetry(
                        f"Daemon trigger {target_name} REFUSED",
                        skill="sys.daemon")
                    return 1
                print(f"=== \u25b6\ufe0f The manual run of the on-demand service {target_name} (the closed software contour) ===")
                state_path = os.path.join(os.path.expanduser("~/.and_os"), "var", "supervisor_state.json")
                svc = _await_service_settle(state_path, target_name,
                                            timeout=timeout,
                                            trigger_time_str=trigger_time_str)
                if svc is None:
                    sys.stderr.write(f"[sys_daemon] Timeout: {target_name} did not settle within {timeout:.0f}s (the run may still finish, check the daemon grid)\n")
                    return 1
                code = svc.get("last_exit_code")
                if code == 0:
                    print(f"  \u2705 {target_name} finished: exit 0 (status {svc.get('status')})")
                    auto_log_telemetry(f"Daemon supervisor trigger {target_name} (exit 0)", skill="sys.daemon")
                    return 0
                sys.stderr.write(f"[sys_daemon] {target_name} finished with exit {code} (status {svc.get('status')}) — the run output is in ~/.and_os/logs/{target_name}.err.log\n")
                auto_log_telemetry(f"Daemon supervisor trigger {target_name} (exit {code})", skill="sys.daemon")
                return 1
            # 27.11 (the operator GO): explicit start/stop for the on-demand
            # residents (the Ftrack gantt contours) — the same closed
            # software contour as trigger, the same single code path
            # (Rule #28).
            if args.action in ("start", "stop"):
                if not target_name:
                    s_sock.close()
                    sys.stderr.write(
                        f"[sys_daemon] Error: {args.action} requires the "
                        f"service id (e.g. gantt_contours)\n")
                    return 2
                s_sock.sendall(f"{args.action.upper()} {target_name}".encode("utf-8"))
                data = _recv_full(s_sock)
                resp = json.loads(data.decode("utf-8"))
                s_sock.close()
                result = resp.get("result", "")
                if result == "OK":
                    glyph = "\u25b6\ufe0f" if args.action == "start" else "\u23f9"
                    print(f"=== {glyph} The {args.action} of the on-demand "
                          f"service {target_name} (the closed software contour) ===")
                    print(f"  [OK] {target_name} -> {resp.get('status', '?')}")
                    auto_log_telemetry(
                        f"Daemon supervisor {args.action} {target_name}",
                        skill="sys.daemon")
                    return 0
                reason = {
                    "NOT_FOUND": f"service '{target_name}' not found — the action was NOT executed",
                    "CRON_SERVICE": (f"service '{target_name}' is a scheduled cron — "
                                     f"use: sys_cli daemon trigger {target_name}"),
                    "AUTOSTART_SERVICE": (f"service '{target_name}' is always-on "
                                          f"(managed by the boot mesh) — "
                                          f"use: sys_cli daemon restart {target_name}"),
                }.get(result, f"unexpected supervisor result {result!r}")
                sys.stderr.write(f"[sys_daemon] Error: {reason}\n")
                return 1
            if args.action == "restart":
                wire_cmd = f"RESTART {target_name}".strip() if target_name else "RESTART"
            else:
                wire_cmd = "STATUS"
            s_sock.sendall(wire_cmd.encode("utf-8"))
            # M-K9/A-F15 (audit 13.14): drain-until-EOF — the comment
            # claimed this since 26.11, the single recv(65536) below did
            # not. H-4: a RESTART-all runs synchronously on the
            # supervisor loop and can outlast the 5s socket timeout — the
            # restart response gets a bounded 120s window; the kickstart
            # fallback stays reserved for connect-refused (except path).
            data = _recv_full(s_sock,
                              timeout=120.0 if args.action == "restart"
                              else 5.0)
            resp = json.loads(data.decode("utf-8"))
            s_sock.close()
            if "error" in resp:
                sys.stderr.write(f"[sys_daemon] Supervisor IPC error: {resp['error']}\n")
                return 1
            if args.action == "restart":
                result = resp.get("result", "OK")
                if result == "NOT_FOUND":
                    # S-08 (25.11): the supervisor says the target
                    # does not exist — printing [OK] over it masked
                    # operator typos.
                    print(f"  [ERROR] Сервис '{target_name}' не найден — "
                          f"перезапуск НЕ выполнен (NOT_FOUND).", file=sys.stderr)
                    return 1
                print(f"=== 🔄 The restart of the background daemon {target_name or 'all'} via the supervisor IPC ===")
                print(f"  [OK] {result}")
            else:
                print(f"=== ⚙️ AnD os Master Supervisor Daemon Grid ===")
                sup_metrics = resp.get("supervisor") or {}
                if sup_metrics.get("uptime_sec"):
                    print(f"  (supervisor: up {int(sup_metrics['uptime_sec'])}s, "
                          f"cpu {sup_metrics.get('cpu_pct', 0)}%, rss {sup_metrics.get('rss_mb', 0)}MB)")
                for s_info in resp.get("services", []):
                    st = s_info.get("status", "?")
                    st_icon = "🟢" if st in ("HEALTHY", "UP", "SCHEDULED", "ON_DEMAND", "RUNNING") else "🔴"
                    bits = [f"PID {s_info.get('pid', '-')}", f"port {s_info.get('port') or '-'}",
                            f"fail {s_info.get('fail_count', 0)}"]
                    if s_info.get("uptime_sec") is not None:
                        bits.append(f"up {int(s_info.get('uptime_sec', 0))}s")
                    if s_info.get("next_run"):
                        bits.append(f"next {s_info.get('next_run')}")
                    print(f"  • {st_icon} {s_info.get('id', '?')}: {st} ({', '.join(bits)})")
            auto_log_telemetry(f"Daemon supervisor {args.action}", skill="sys.daemon")
            return 0
        except (OSError, ValueError) as err:
            # H-4 (audit 13.14): a recv/send timeout AFTER a successful
            # connect means the supervisor is BUSY (a synchronous
            # RESTART-all can outlast the socket timeout) — it is NOT
            # dead. The old code fell through to the kickstart fallback
            # below and SIGKILLed the supervisor mid-restart (the
            # 24.11/27.11 flap class, response-timeout leg). Kickstart
            # stays reserved for connect-refused-after-retries.
            if sup_connected and args.action in ("restart", "trigger"):
                sys.stderr.write(
                    "[sys_daemon] The supervisor is connected but did not "
                    f"answer '{args.action}' in time ({err}) — it may still "
                    "be executing; re-check with 'sys_cli daemon status'. "
                    "The supervisor was NOT restarted.\n")
                auto_log_telemetry(
                    f"Daemon {args.action} {target_name} busy-timeout",
                    skill="sys.daemon")
                return 1
            sys.stderr.write(f"[sys_daemon] Notice: the supervisor socket was unavailable, the per-service fallback is used: {err}\n")

    if args.action == "status":
        # A-F20 (audit 13.14): the phantom 4-service launchctl grid (the
        # legacy ids ceased to exist with the 23.11 gantt merge) is
        # REMOVED. During a socket outage the operator saw fictional rows
        # before the real grid — misdirection at exactly the moment
        # clarity matters. The fresh state-file grid below is the honest
        # picture.
        print("=== ⚙️ The background services and the daemons of the macOS (AnD os LaunchAgents) ===")
        # 24.11 MR-11: the launchd rows above are only 4 phantom
        # plists (the real services are supervisor-managed, not
        # launchd-managed) — when the command socket is down this
        # fallback previously printed ONLY those rows, reading as
        # "0 active services" while the supervisor was alive.
        # Surface the real picture from the fresh state file.
        state_path = os.path.expanduser("~/.and_os/var/supervisor_state.json")
        try:
            st_age_h = (time.time() - os.path.getmtime(state_path)) / 3600
            with open(state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            svcs = st.get("services", {})
            if isinstance(svcs, dict) and svcs:
                alive_n = sum(1 for v in svcs.values()
                              if isinstance(v, dict) and v.get("pid"))
                freshness = "" if st_age_h <= 24 else f" (STALE {st_age_h:.0f}h)"
                print(f"=== 🧠 The supervisor-managed services "
                      f"(state file {st.get('timestamp', '?')}{freshness}; command socket down) ===")
                print(f"  • supervisor pid {st.get('supervisor_pid')} | "
                      f"{len(svcs)} services | {alive_n} with live pid")
                for sid, v in sorted(svcs.items()):
                    if not isinstance(v, dict):
                        continue
                    bits = [str(v.get("state") or v.get("status") or "?")]
                    if v.get("pid"):
                        bits.append(f"pid {v['pid']}")
                    if v.get("next_run"):
                        bits.append(f"next {v['next_run']}")
                    print(f"  • {sid}: {', '.join(bits)}")
        except (OSError, ValueError) as err:
            sys.stderr.write(f"[sys_daemon] Notice: supervisor state file unreadable: {err}\n")
        auto_log_telemetry(f"Daemon {args.action}", skill="sys.daemon")
        return 0

    if args.action in ("start", "stop"):
        # F-L3-2 (27.11, C5 live case): an explicit start/stop that cannot
        # reach the supervisor socket must NOT kickstart the supervisor — the
        # 10:11 / 10-parallel-START flap killed the in-flight spawn and left
        # the service OFF. Report the unreachable state honestly; the operator
        # re-runs or checks 'sys_cli daemon status'. (The kickstart below is
        # reserved for an explicit `restart`.)
        sys.stderr.write(
            f"[sys_daemon] Error: the supervisor socket is unavailable; "
            f"{args.action} '{target_name}' was NOT executed and the "
            f"supervisor was NOT restarted. Re-run, or check "
            f"'sys_cli daemon status'.\n")
        auto_log_telemetry(
            f"Daemon {args.action} {target_name} socket-unavailable",
            skill="sys.daemon")
        return 1

    # restart/trigger fallback: the real supervisor plist (S-16, 25.11) — it
    # restarts gracefully and re-adopts the running residents (D-12).
    print(f"=== 🔄 The restart of the background daemon {target_name or 'all'} (supervisor) ===")
    plist_path = os.path.join(LAUNCH_AGENTS_DIR, SUPERVISOR_PLIST + ".plist")
    if os.path.exists(plist_path):
        res = subprocess.run(
            [_require_binary("launchctl"), "kickstart", "-k",
             f"gui/{os.getuid()}/{SUPERVISOR_PLIST}"],
            capture_output=True, text=True)
        if res.returncode == 0:
            print(f"  [OK] The supervisor was restarted and re-adopted the running residents.")
            auto_log_telemetry(f"Daemon {args.action}", skill="sys.daemon")
            return 0
        sys.stderr.write(f"  [!] The supervisor restart error: {res.stderr.strip()}\n")
        auto_log_telemetry(f"Daemon {args.action} FAILED", skill="sys.daemon")
        return 1
    sys.stderr.write(f"  [!] The Plist file was not found: {plist_path}\n")
    auto_log_telemetry(f"Daemon {args.action} PLIST_MISSING", skill="sys.daemon")
    return 1


def cmd_islands(args: Any) -> None:
    islands_data = [
        {
            "num": 1,
            "name": "Universal Knowledge Base",
            "path": "Clippings/CONTEXT.md",
            "domain": "Клиппинг, Заметки, Саммари, Таксономия тегов",
            "realm": "Shared Knowledge Base",
            "paths": ["Clippings/", "Tags/", "CG_core/Статьи/"],
            "scripts": ["and_os/bin/sys_cli.py find", "quick_knowledge_db.py"],
            "daemons": ["None (File-based index)"],
            "bridges": "Остров 2 (CG_core), Остров 3 (Ta-Bu), Остров 4 (Story)"
        },
        {
            "num": 2,
            "name": "Consulting & Media",
            "path": "CG_core/CONTEXT.md",
            "domain": "Консалтинг, CG/VFX Экспертиза, Фабрика контента, Школа Scream School",
            "realm": "Author Workshop (CG_core/) ⟷ AI Analytics (Nero/cg_core/)",
            "paths": ["CG_core/", "Industry/", "Nero/cg_core/"],
            "scripts": ["cg_core.py", "cg-content-factory", "cg-core-consulting"],
            "daemons": ["None (Event-triggered)"],
            "bridges": "Остров 1 (Knowledge), Остров 3 (Ta-Bu), Остров 5 (Studio)"
        },
        {
            "num": 3,
            "name": "Startup Incubator",
            "path": "Ta-Bu/CONTEXT.md",
            "domain": "Стартапы, B2B SaaS, Бот-архитектура, Unit-экономика, Гранты ИРИ",
            "realm": "Author Workshop (Ta-Bu/) ⟷ AI Analytics (Nero/ta_bu/)",
            "paths": ["Ta-Bu/", "Nero/ta_bu/"],
            "scripts": ["ta-bu-plan", "investor-outreach", "closed_loop.py"],
            "daemons": ["None (Operational)"],
            "bridges": "Остров 2 (CG_core), Остров 5 (Product), Остров 6 (Finance)"
        },
        {
            "num": 4,
            "name": "Narrative & Books",
            "path": "Story/CONTEXT.md",
            "domain": "Сценарии (Чудобус, Бар, Жесть), Книги, Сторителинг, Библии миров",
            "realm": "Author Workshop (Story/, Book/) ⟷ AI Analytics (Nero/story/, Nero/book/)",
            "paths": ["Story/", "Book/", "Nero/story/", "Nero/book/"],
            "scripts": ["script_chunker.py", "story-dev", "book-hub"],
            "daemons": ["None (Hermetic writing)"],
            "bridges": "Остров 5 (Production previs), Остров 7 (ComfyUI / 3D)"
        },
        {
            "num": 5,
            "name": "Studio Production",
            "path": "Product/CONTEXT.md",
            "domain": "Студийное CG-производство, Studio, 15 департаментов, Ftrack, Weeek",
            "realm": "Execution Workspace (Product/, Tasks/) ⟷ AI Analytics (Nero/work/)",
            "paths": ["Product/", "Tasks/", "Studio/", "Nero/work/"],
            "scripts": ["and_os/bin/sys_cli.py ftrack", "employee-hub", "task_aggregator.py"],
            "daemons": ["ftrack_gantt (:8087, :8092 via LaunchAgents)"],
            "bridges": "Остров 3 (Ta-Bu), Остров 4 (Story animatics), Остров 7 (Pulsar 3D)"
        },
        {
            "num": 6,
            "name": "Creator Profile & Clinical Health",
            "path": "Nero/CONTEXT.md",
            "domain": "Клиническое здоровье семьи (UC, биомаркеры), Half Ironman, Личные цели, Финансы",
            "realm": "Sovereign Brain Realm (Nero/ - Single Source of Truth)",
            "paths": ["Nero/profile/health/", "Nero/profile/sport/", "Nero/profile/finance/", "Nero/profile/goals/"],
            "scripts": ["health-diagnostics-hub", "endurance-training-plan", "portfolio-summary"],
            "daemons": ["None (Passive 7-day interval health guard)"],
            "bridges": "Остров 8 (and_os Core Highways), Остров 5 (Energy & Production)"
        },
        {
            "num": 7,
            "name": "Pulsar 3D Tooling & Apps",
            "path": "Nero/pulsar/INDEX.md",
            "domain": "Внешние сервисы, Дашборды, Headless 3D Pipeline, Comfy-USD, Blender",
            "realm": "External Execution Muscle (Pulsar Space / WORK/pulsar/)",
            "paths": ["and_os/opt/apps/", PULSAR_ROOT, "Nero/pulsar/"],
            "scripts": ["cg_core.py", "cg-pipeline", "server.py"],
            "daemons": ["ftrack_gantt (:8087, :8092)", "comfyui (:8188)"],
            "bridges": "Остров 4 (Story), Остров 5 (Studio assets), Остров 8 (Kernel Bus)"
        },
        {
            "num": 8,
            "name": "and_os Kernel, Terminal & System Compiler",
            "path": "and_os/opt/terminal/CONTEXT.md",
            "domain": "Суверенное ядро ОС, FHS дерево, CLI, компилятор, шина D-Bus, Web GUI (:8099)",
            "realm": "Sovereign System Core (and_os/)",
            "paths": ["and_os/bin/", "and_os/sbin/", "and_os/etc/", "and_os/lib/", "and_os/var/", "and_os/opt/terminal/"],
            "scripts": ["and_os/bin/sys_cli.py", "sys_bus.py", "build_os.py", "context_router.py"],
            "daemons": ["vfs_daemon.py", "sys_bus.py daemon"],
            "bridges": "Сквозной контроль над всеми Островами (1-7), Аудит 25 векторов"
        },
        {
            "num": 9,
            "name": "Mobile App & Game Engineering (Xcode / iOS)",
            "path": "Nero/xcode/CONTEXT.md",
            "domain": "Нативные мобильные игры и приложения для Apple (iOS/macOS), Swift, SpriteKit, SwiftUI",
            "realm": "External Code Muscle (WORK/xcode/) & Brain Spec (Nero/xcode/)",
            "paths": ["Nero/xcode/", XCODE_ROOT],
            "scripts": ["ios-game-builder (Skill)", "swift", "xcodebuild", "xcrun simctl"],
            "daemons": ["Xcode Simulator (On-Demand)"],
            "bridges": "Остров 1 (Clippings/ASO), Остров 3 (Ta-Bu/MVP), Остров 4 (Story/Narrative), Остров 6 (Nero/Dev Accounts), Остров 7 (Pulsar/Sprites & SFX)"
        },
    ]

    selected_info = getattr(args, "info", None)
    if selected_info:
        matched = [isl for isl in islands_data if isl["num"] == selected_info]
        if matched:
            isl = matched[0]
            full_p = os.path.join(VAULT_ROOT, isl["path"])
            exists = "🟢 Активен" if os.path.exists(full_p) else "🔴 Отсутствует"
            print(f"==================================================")
            print(f"🏝️ ПАСПОРТ ОСТРОВА {isl['num']}: {isl['name']}")
            print(f"==================================================")
            print(f"  • Статус входа: {exists} ({isl['path']})")
            print(f"  • Топологический Realm: {isl['realm']}")
            print(f"  • Сфера ответственности: {isl['domain']}")
            print(f"  • Связанные пути:")
            for p in isl["paths"]:
                print(f"      - {p}")
            print(f"  • Ключевые скрипты и утилиты:")
            for s in isl["scripts"]:
                print(f"      - {s}")
            print(f"  • Фоновые демоны / сервисы:")
            for d in isl["daemons"]:
                print(f"      - {d}")
            print(f"  • Межостровные мосты: {isl['bridges']}")
            print(f"==================================================")
            auto_log_telemetry(f"Islands info #{selected_info}", skill="sys.islands")
            return

    print("=== 🏝️ Архитектура 9 Логических Островов AnD os v1.10.0 ===")
    for isl in islands_data:
        full_p = os.path.join(VAULT_ROOT, isl["path"])
        exists = "🟢" if os.path.exists(full_p) else "🔴"
        print(f"  {exists} Остров {isl['num']}: {isl['name']}")
        print(f"     Файл: {isl['path']} | Realm: {isl['realm']}")
        print(f"     Область: {isl['domain']}")
    print("\n🌉 Связность: 100% Zero-Isolation — сквозные кросс-магистрали активны.")
    print("💡 Для детального паспорта используй: sys_cli.py islands --info <1-9>")
    auto_log_telemetry("Islands listing", skill="sys.islands")

def cmd_backup(args: Any) -> int:
    flags = []
    if getattr(args, "status", False):
        flags.append("--status")
    res = run_script("backup_engine.py", flags)
    print(res["stdout"])
    if res["stderr"]:
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry(f"Vault backup ({'status' if getattr(args, 'status', False) else 'run'})", skill="sys.backup")
    return res.get("returncode", 0)

def cmd_event(args: Any) -> int:
    flags = [args.action]
    if args.action == "emit":
        flags.extend(["--type", args.type])
        if args.payload:
            flags.extend(["--payload", args.payload])
        if args.source:
            flags.extend(["--source", args.source])
    elif args.action == "list":
        if args.count:
            flags.extend(["-n", str(args.count)])
        if args.json:
            flags.append("--json")
    res = run_script("sys_bus.py", flags)
    print(res.get("stdout", ""))
    if res.get("stderr"):
        print(res["stderr"], file=sys.stderr)
    auto_log_telemetry(f"Event bus: {args.action}", skill="sys.event")
    return res.get("returncode", 0)

def cmd_toolchain(args: Any) -> None:
    """Управление и аудит соответствия тулчейна (Rule #68)."""
    from and_os.lib.core.toolchain import ToolchainManager
    tm = ToolchainManager()
    
    if args.action == "status":
        print(tm.format_status_report())
    elif args.action == "check":
        res = tm.check_parity()
        if res["passed"]:
            print("🟢 Toolchain Parity: PASS (All runtimes match golden stack)")
            sys.exit(0)
        else:
            print("🔴 Toolchain Parity: FAIL")
            for err in res["errors"]:
                print(f"  - {err}")
            sys.exit(1)
    elif args.action == "sync":
        print("🔄 Синхронизация зависимостей канонического окружения and_os/.venv через uv...")
        lock_file = os.path.join(VAULT_ROOT, "and_os/etc/requirements.lock")
        venv_py = os.path.join(VAULT_ROOT, "and_os/.venv/bin/python")
        if not os.path.exists(lock_file):
            print("❌ requirements.lock не найден. Запустите компиляцию.")
            sys.exit(1)
        res = subprocess.run([_require_binary("uv"), "pip", "sync", lock_file, "--python", venv_py],
                             capture_output=True, text=True)
        if res.returncode == 0:
            print("✅ Зависимости and_os/.venv успешно синхронизированы.")
            print(res.stdout)
        else:
            print(f"❌ Ошибка синхронизации: {res.stderr}")
            sys.exit(1)
    auto_log_telemetry(f"Toolchain: {args.action}", skill="sys.toolchain")
