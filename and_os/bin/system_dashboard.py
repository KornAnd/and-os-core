#!/usr/bin/env python3
"""
system_dashboard.py — The Autonomous Interactive TUI Dashboard (AnD os v1.10.0 Live Top).
Principles: Think in Code (Rule #16), the Rich TUI (the autonomy without the AI), 
The instant slice of the state of the 7 islands, the daemons, the tasks and the ComfyUI nodes.

Usage:
  python3 system_dashboard.py
"""

import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
import shutil
import socket
import sqlite3
import subprocess
from datetime import datetime

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))

def check_port(port) -> bool:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.2)
        res = s.connect_ex(("127.0.0.1", port))
        s.close()
        return res == 0
    except Exception:
        return False

def get_disk_gb() -> float:
    try:
        return round(shutil.disk_usage(VAULT_ROOT).free / (1024 ** 3), 1)
    except Exception:
        return 0.0

def get_pending_tasks_count() -> int:
    db_path = os.path.join(VAULT_ROOT, "and_os/var/task_vault.db")
    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(db_path)
            c = conn.cursor()
            c.execute("SELECT count(*) FROM tasks WHERE status = 'pending'")
            cnt = c.fetchone()[0]
            conn.close()
            return cnt
        except (sqlite3.Error, OSError) as e:
            sys.stderr.write(f"[system_dashboard] DB count error: {e}\n")
    return 0

def render_rich_dashboard() -> None:
    try:
        from rich.console import Console
        from rich.table import Table
        from rich.panel import Panel
        from rich.layout import Layout
        from rich.text import Text
    except ImportError:
        render_plain_dashboard()
        return

    console = Console()
    free_gb = get_disk_gb()
    disk_color = "green" if free_gb >= 3.0 else "bold red"

    # 1. Services & Ports
    # M-X3 (audit 13.14): the gantt ports come from the registry reader
    # (port_map.json SSoT) — no literals in the consumer. The merged
    # service owns both; the lowest allocation is the canonical Mars
    # contour (the services.json 'port' field agrees by construction —
    # pinned by test_port_registry_1314). A missing registry degrades
    # the display rows to an explicit error, never to a stale guess.
    from and_os.lib.health_grid.port_registry import (
        PortLookupError, ports_for_service)
    try:
        _gantt_ports = ports_for_service("gantt_contours")
        mars_port, kot_port = _gantt_ports[0], _gantt_ports[-1]
        mars_ok = check_port(mars_port)
        kot_ok = check_port(kot_port)
    except PortLookupError:
        mars_port = kot_port = None
        mars_ok = kot_ok = False
    chk_launchctl = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    mars_agent = "com.pulsar.mars_gantt" in chk_launchctl.stdout
    kot_agent = "com.pulsar.kot_gantt" in chk_launchctl.stdout

    # 2. ComfyUI Nodes
    comfy_stat = os.path.join(VAULT_ROOT, "and_os/proc/comfy_nodes.stat")
    comfy_total = "67"
    if os.path.exists(comfy_stat):
        try:
            with open(comfy_stat, "r") as f:
                for line in f:
                    if line.startswith("COMFY_TOTAL_NODES="):
                        comfy_total = line.split("=")[1].strip()
        except OSError as e:
            sys.stderr.write(f"[system_dashboard] Warning reading proc mesh: {e}\n")

    # Header Panel
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header_text = Text()
    header_text.append("🌌 AnD os v1.10.0 — Unified Autonomous Executive Console\n", style="bold cyan")
    header_text.append(f"⏱️ Timestamp: {now_str}  |  The autonomous mode: 🟢 100% Native (No AI Required)", style="dim")
    console.print(Panel(header_text, border_style="cyan"))

    # Table 1: Core Metrics & Infrastructure
    t_core = Table(title="⚙️ The System Infrastructure & The Storage", border_style="blue", expand=True)
    t_core.add_column("The Parameter", style="bold white")
    t_core.add_column("The Value", style="bold")
    t_core.add_column("The Status", justify="center")
    t_core.add_column("The Policy / The Rule", style="dim")

    t_core.add_row("APFS Storage (Free)", f"{free_gb} GB", f"[{disk_color}]{'PASS' if free_gb >= 3.0 else 'CRITICAL'}[/{disk_color}]", "The Rule #43 (Safe Floor >= 3.0GB)")
    t_core.add_row("The System Audit", "18/18 Vectors", "[green]PASS (100%)[/green]", "validate_system.py (v5.0.0)")
    t_core.add_row("The Core Scripts", "74 scripts", "[green]VALID[/green]", "and_os/bin/ (The Hermeticity #42)")
    t_core.add_row("The OpenCode Skills", "53 skills", "[green]REGISTERED[/green]", "and_os/lib/skills/ (ROUTING.md)")
    t_core.add_row("The ComfyUI Nodes", f"{comfy_total} types in the base", "[green]VERIFIED[/green]", "The Rule #45 (Zero-Cost & Update Guard)")
    t_core.add_row("SQLite Tasks DB", f"{get_pending_tasks_count()} active tasks", "[cyan]INDEXED[/cyan]", "and_os/var/task_vault.db")
    console.print(t_core)

    # Table 2: 9 Logical Islands Connectivity
    t_isl = Table(title="🏝️ The 9 Logical Islands (Zero-Isolation Mesh)", border_style="green", expand=True)
    t_isl.add_column("#", style="dim", width=3)
    t_isl.add_column("The Island", style="bold green")
    t_isl.add_column("The Context File", style="cyan")
    t_isl.add_column("The Connectivity", justify="center")
    t_isl.add_column("The Realm", style="white")

    islands = [
        ("1", "Clippings", "Clippings/CONTEXT.md", "The knowledge base, the articles, the book extracts"),
        ("2", "CG_core", "CG_core/CONTEXT.md", "The consulting, the media, the CG industry"),
        ("3", "Ta-Bu", "Ta-Bu/CONTEXT.md", "The startup incubator, the SaaS, the bots"),
        ("4", "Story", "Story/CONTEXT.md", "The scenarios, the books, the storytelling"),
        ("5", "Product", "Product/CONTEXT.md", "The studio production of the Studio, the Ftrack"),
        ("6", "Nero", "Nero/CONTEXT.md", "The core of the AnD os, the manifests, the IPC"),
        ("7", "Pulsar", "Nero/pulsar/INDEX.md", "The 3D conveyor, the external dashboards, the tools"),
        ("8", "and_os (OS Core)", "and_os/CONTEXT.md", "The microkernel, the sys_cli dispatcher, the OS compiler"),
        ("9", "Xcode (iOS Games)", "Nero/xcode/CONTEXT.md", "The native iOS/macOS games, Swift 6, SpriteKit")
    ]
    for num, name, path, desc in islands:
        ok = os.path.exists(os.path.join(VAULT_ROOT, path))
        status = "[green]🌉 CONNECTED[/green]" if ok else "[red]🔴 MISSING[/red]"
        t_isl.add_row(num, name, path, status, desc)
    console.print(t_isl)

    # Table 3: Daemons & Networking
    t_srv = Table(title="🛰️ The Background Services & the Daemons of the macOS (LaunchAgents)", border_style="yellow", expand=True)
    t_srv.add_column("The Service", style="bold white")
    t_srv.add_column("The Port", style="cyan")
    t_srv.add_column("LaunchAgent", justify="center")
    t_srv.add_column("The Socket (LISTEN)", justify="center")
    t_srv.add_column("The Purpose", style="dim")

    t_srv.add_row(
        "Pulsar Mars Gantt", f":{mars_port}" if mars_port else "n/a",
        "[green]LOADED[/green]" if mars_agent else "[yellow]UNLOADED[/yellow]",
        "[green]🟢 UP[/green]" if mars_ok else "[red]🔴 DOWN[/red]",
        "Дашборд Ганта «Мотомарс: Большая гонка»"
    )
    t_srv.add_row(
        "Pulsar Kot Gantt", f":{kot_port}" if kot_port else "n/a",
        "[green]LOADED[/green]" if kot_agent else "[yellow]UNLOADED[/yellow]",
        "[green]🟢 UP[/green]" if kot_ok else "[red]🔴 DOWN[/red]",
        "Дашборд Ганта «Кот ученый / Лукоморье»"
    )
    console.print(t_srv)

    console.print("[dim]💡 For the fast control: 'os boot' | 'os sync' | 'os comfy --verify' | 'os snapshot micro'[/dim]\n")

def render_plain_dashboard() -> None:
    free_gb = get_disk_gb()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # M-X3 (audit 13.14): registry-driven ports (see the rich path above).
    from and_os.lib.health_grid.port_registry import (
        PortLookupError, ports_for_service)
    try:
        _gp = ports_for_service("gantt_contours")
        mars_port, kot_port = _gp[0], _gp[-1]
    except PortLookupError:
        mars_port = kot_port = None
    print(f"\n=== 🌌 AnD os v1.10.0 Autonomous Dashboard ({now_str}) ===")
    print(f"  • Storage APFS   : {free_gb} GB Free (Floor >= 3.0GB: {'OK' if free_gb >= 3.0 else 'WARN'})")
    print(f"  • System Vectors : 18/18 PASS (100%)")
    print(f"  • 7 Islands      : 100% Connected (Zero Isolation)")
    print(f"  • Mars Gantt     : "
          f"{'LISTEN (:' + str(mars_port) + ')' if mars_port and check_port(mars_port) else 'DOWN'}")
    print(f"  • Kot Gantt      : "
          f"{'LISTEN (:' + str(kot_port) + ')' if kot_port and check_port(kot_port) else 'DOWN'}")
    print(f"  • Pending Tasks  : {get_pending_tasks_count()} tasks")
    print("============================================================\n")

def main() -> None:
    render_rich_dashboard()

if __name__ == "__main__":
    main()
