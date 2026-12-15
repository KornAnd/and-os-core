#!/usr/bin/env python3
"""
vfs_bridge.py — CLI Router and Bridge for VFS Subsystem in AnD os v1.10.0.
Part of AnD os Binary Bridges (and_os/bin/).

Commands:
  sys_cli.py vfs --status
  sys_cli.py vfs --find <query> [--island <name>] [--ext <ext>]
  sys_cli.py vfs --sync
  sys_cli.py vfs --start-daemon
  sys_cli.py vfs --stop-daemon
"""

import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
import subprocess
from datetime import datetime

BIN_DIR = os.path.dirname(os.path.realpath(__file__))
AND_OS_ROOT = os.path.abspath(os.path.join(BIN_DIR, ".."))
VAULT_ROOT = os.path.abspath(os.path.join(AND_OS_ROOT, ".."))
VAR_DIR = os.path.join(AND_OS_ROOT, "var")
PID_FILE = os.path.join(VAR_DIR, "vfs_daemon.pid")

# Add lib to sys.path
LIB_DIR = os.path.join(AND_OS_ROOT, "lib")
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)
# sbin for the shared daemon primitives (audit H-2: one zombie-aware
# liveness semantics; EXIT_GUARD_BUSY single-sourced from the daemon).
SBIN_DIR = os.path.join(AND_OS_ROOT, "sbin")
if SBIN_DIR not in sys.path:
    sys.path.insert(0, SBIN_DIR)
from vfs_common import pid_is_healthy  # noqa: E402
from vfs_daemon import EXIT_GUARD_BUSY  # noqa: E402

from vfs.vfs_engine import VFSEngine


def is_daemon_running() -> int:
    """Zombie-aware liveness + single token source (audit H-2/C F-15).

    The second candidate (~/.and_os/var/vfs_daemon.pid) was vestigial —
    no writer ever produced it. The kill-0 probe read a <defunct> as
    'alive' (the 13.14 corpse-era semantics); the shared primitive is
    zombie-aware.
    """
    if os.path.exists(PID_FILE):
        try:
            with open(PID_FILE, "r") as f:
                pid = int(f.read().strip())
            if pid_is_healthy(pid):
                return pid
            # A stale/dead token is loud, never a silent pass.
            sys.stderr.write(
                f"[vfs_bridge] stale pidfile: PID {pid} is not healthy "
                "(dead/zombie)\n")
        except (OSError, ValueError) as err:
            sys.stderr.write(f"[vfs_bridge] unreadable pidfile: {err}\n")
    return 0


def cmd_status() -> None:
    engine = VFSEngine()
    stats = engine.get_vfs_stats()
    pid = is_daemon_running()
    
    resource_badge = ""
    if pid:
        try:
            res = subprocess.run(["ps", "-o", "rss,%cpu", "-p", str(pid)], capture_output=True, text=True)
            lines = res.stdout.strip().splitlines()
            if len(lines) > 1:
                parts = lines[1].split()
                rss_mb = round(int(parts[0]) / 1024, 2)
                cpu_pct = parts[1]
                resource_badge = f" [RAM: {rss_mb} MB | CPU: {cpu_pct}%]"
        except (ValueError, IndexError) as e:
            sys.stderr.write(f"[vfs_bridge] Warning parsing ps output: {e}\n")

    daemon_badge = f"🟢 ACTIVE (PID {pid}){resource_badge}" if pid else "⚪ INACTIVE (On-Demand Mode)"
    db_size_kb = round(os.path.getsize(stats["db_path"]) / 1024, 1) if os.path.exists(stats["db_path"]) else 0
    
    print(f"=== 🛰️ AnD os v1.10.0 Virtual File System (VFS Status) ===")
    print(f"📡 Daemon status: {daemon_badge}")
    print(f"📁 Total files in the index: {stats['total_files']} (Notes: {stats['markdown_notes']})")
    print(f"💾 State database: {os.path.basename(stats['db_path'])} ({db_size_kb} KB)")
    print("\n🏝️ Distribution by Islands:")
    for isl, cnt in sorted(stats["islands_breakdown"].items()):
        print(f"  • {isl}: {cnt} files")


def cmd_find(query: str, island: str = None, ext: str = None, limit: int = 15) -> None:
    engine = VFSEngine()
    results = engine.find_files(query=query, island=island, ext=ext, limit=limit)
    
    print(f"=== 🔍 VFS search results for the query '{query or '*'}' ({len(results)} found) ===")
    if not results:
        print("Nothing found.")
        return
        
    for r in results:
        title_str = f" «{r['title']}»" if r["title"] else ""
        tags_str = f" [{r['tags']}]" if r["tags"] else ""
        print(f"  • [[{r['rel_path']}]] ({r['island']}){title_str}{tags_str}")


def cmd_sync() -> None:
    engine = VFSEngine()
    print("🔄 Launching the full VFS index synchronization...")
    res = engine.bootstrap_scan(VAULT_ROOT)
    print(f"✅ VFS synchronized: {res['scanned']} files in {res['elapsed_seconds']} s.")


def cmd_start_daemon() -> None:
    pid = is_daemon_running()
    if pid:
        print(f"⚠️ VFS Daemon is already running (PID {pid}).")
        return
    daemon_script = os.path.join(AND_OS_ROOT, "sbin/vfs_daemon.py")
    log_file = os.path.join(VAR_DIR, "vfs_daemon.log")
    # Rule #68 (audit C F-16): the Golden Stack interpreter — whoever
    # runs `sys_cli vfs --start` must not define the daemon's python.
    golden_python = os.path.join(AND_OS_ROOT, ".venv", "bin", "python3")
    out = open(log_file, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [golden_python, daemon_script, "--watch"],
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=out,
        start_new_session=True
    )
    # Honest launch report (audit H-2): the daemon's flock guard exits
    # 75 within a second when another instance holds the lock — wait
    # for the verdict instead of printing "launched" unconditionally.
    try:
        rc = proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        rc = None  # still alive after 3s = a running daemon
    if rc == EXIT_GUARD_BUSY:
        print("⚠️ VFS Daemon is already running (lifetime lock held) — "
              "nothing launched.")
    elif rc not in (None, 0):
        print(f"❌ VFS Daemon failed to start (exit {rc}); log: "
              f"{os.path.relpath(log_file, VAULT_ROOT)}")
    else:
        print(f"🚀 VFS Daemon launched in the background (PID {proc.pid}). "
              f"Log: {os.path.relpath(log_file, VAULT_ROOT)}")


def cmd_stop_daemon() -> None:
    daemon_script = os.path.join(AND_OS_ROOT, "sbin/vfs_daemon.py")
    # Rule #68 (audit C F-16): golden pin, not the caller's interpreter.
    golden_python = os.path.join(AND_OS_ROOT, ".venv", "bin", "python3")
    subprocess.run([golden_python, daemon_script, "--stop"])


def cmd_pulsar() -> None:
    from vfs.pulsar_bridge import PulsarStateBridge
    bridge = PulsarStateBridge()
    projs = bridge.scan_and_sync()
    
    print(f"=== 🚀 Pulsar Space Modules & Services Matrix ({len(projs)} projects) ===")
    for p in projs:
        act = "🟢" if p["is_active"] else "⚪"
        port = f":{p['port']}" if p["port"] else "no-port"

        score = p.get("compliance_score", 0)
        issues = p.get("compliance_issues", "")
        if score == 100:
            comp_badge = "🟢 100% OK"
        elif score >= 75:
            comp_badge = f"🟡 {score}% WRN"
        else:
            comp_badge = f"🔴 {score}% ERR"

        # 16.11: status lines carry no trailing time markers (cache age).
        print(f"  {act} [{p['category']:17}] {p['name']:24} ({port:7}) [{comp_badge}]")
        if issues:
            for issue in issues.split(" | "):
                if issue.strip():
                    print(f"      ⚠️  {issue.strip()}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="AnD os VFS CLI Bridge")
    parser.add_argument("--status", action="store_true", help="Print VFS status")
    parser.add_argument("--pulsar", action="store_true", help="Print Pulsar Space modules and services matrix")
    parser.add_argument("--find", type=str, help="Search query")
    parser.add_argument("--island", type=str, help="Filter by island")
    parser.add_argument("--ext", type=str, help="Filter by extension")
    parser.add_argument("--sync", action="store_true", help="Sync VFS state")
    parser.add_argument("--start", action="store_true", help="Start background daemon")
    parser.add_argument("--stop", action="store_true", help="Stop background daemon")
    args = parser.parse_args()

    if args.status:
        cmd_status()
    elif args.pulsar:
        cmd_pulsar()
    elif args.find is not None:
        cmd_find(args.find, island=args.island, ext=args.ext)
    elif args.sync:
        cmd_sync()
    elif args.start:
        cmd_start_daemon()
    elif args.stop:
        cmd_stop_daemon()
    else:
        cmd_status()

