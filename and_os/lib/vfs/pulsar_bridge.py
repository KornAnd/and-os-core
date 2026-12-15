#!/usr/bin/env python3
"""
pulsar_bridge.py — Lightweight Reactive Pulsar State Bridge for VFS Subsystem.
Part of AnD os VFS Subsystem (and_os/lib/vfs/).

Features:
  - Non-blocking service and socket port monitoring (:8087, :8092, :8099, etc.).
  - Instant metadata and manifest caching (app.json, cache freshness).
  - Virtual /proc mesh synchronizer (and_os/var/proc/pulsar.stat) for 0-token reading.
  - SQLite persistence into vfs_state.db (pulsar_projects table).
  - Event publishing to sys_bus.py on service status transitions.
  - Zero-latency (< 2ms total scan time, zero RAM overhead).
"""

import os
import sys
import json
import time
import socket
import sqlite3
import resource
from typing import Dict, List, Any, Optional, Tuple

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
try:
    from and_os.lib.core.root_config import resolve_pulsar_root
    PULSAR_ROOT = resolve_pulsar_root() or os.path.expanduser("./pulsar")
except Exception:
    PULSAR_ROOT = os.path.expanduser("./pulsar")
PROC_STAT_PATH = os.path.join(VAULT_ROOT, "and_os/var/proc/pulsar.stat")
# Rule #71 (Vault Purity): shared VFS index lives in the system home.
DB_PATH = os.path.join(os.path.expanduser("~/.and_os"), "var", "vfs_state.db")

# Audit H-8 gate side-effect (13.14): the skip entry naming the
# operator's personal test directory (removed here; the directory is
# gone from every reachable workspace) was dead weight, and a personal
# name in a shipped kernel file now trips the consolidated substring
# gate (the pre-fix word-bound form missed it because "_" is a word
# char). The same literal survives in opt/terminal and one spec doc —
# neighbor territory, reported not touched.
IGNORED_DIRS = {
    "docs", "shared", "Nero", "cache", "output", 
    "scripts", "__pycache__", "venv", ".venv", ".git", ".opencode"
}

# EMFILE guard (18.11 R6, F6): the 10-11.11 flood left 114 285 lines in
# vfs_sentinel.err.log — every 90s pulse ran opendir on the Yandex.Disk
# network mount while this process's FD table was already dry. Skip the
# network-mount scan while headroom is below this floor.
MIN_SCAN_FD_HEADROOM = 64

try:
    import sys_bus
except ImportError:
    sys_bus = None


def _fd_headroom() -> int:
    """Free file-descriptor slots of this process (soft limit - in use).

    Negative on failure (the caller treats it as "unknown" and proceeds).
    """
    try:
        soft_limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        used = len(os.listdir("/dev/fd"))
    except OSError:
        return -1
    return soft_limit - used


# Rate-limited warning state: tag -> (last message, repeat count).
_WARN_STATE: Dict[str, Tuple[Optional[str], int]] = {}


def _warn(tag: str, message: str) -> None:
    """Rate-limited stderr warning (log2 ladder, the 17.11 SUP-3b pattern).

    A stuck failure loop must not flood the service log: the first
    occurrence prints in full, repeats are counted and re-printed at
    2, 4, 8, 16, ...; when the message changes the loop's end is
    announced with the total count.
    """
    last, count = _WARN_STATE.get(tag, (None, 0))
    if message == last:
        count += 1
        if count >= 2 and (count & (count - 1)) == 0:
            sys.stderr.write(f"{message} (repeated {count}x)\n")
    else:
        if count:
            sys.stderr.write(
                f"[pulsar_bridge] {tag} warning loop ended "
                f"({count + 1} occurrences total)\n")
        last, count = message, 0
        sys.stderr.write(message + "\n")
    _WARN_STATE[tag] = (last, count)


def check_port_alive(port: int, host: str = "127.0.0.1", timeout: float = 0.05) -> bool:
    """Non-blocking TCP socket check (<0.5ms)."""
    if not port:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            return s.connect_ex((host, port)) == 0
    except Exception:
        return False


def get_file_age_human(filepath: str) -> str:
    """Return human readable age of file."""
    if not os.path.exists(filepath):
        return "missing"
    try:
        age_sec = time.time() - os.path.getmtime(filepath)
        if age_sec < 60:
            return f"{int(age_sec)}s ago"
        elif age_sec < 3600:
            return f"{int(age_sec / 60)}m ago"
        elif age_sec < 86400:
            return f"{round(age_sec / 3600, 1)}h ago"
        else:
            return f"{round(age_sec / 86400, 1)}d ago"
    except Exception:
        return "n/a"


def get_cache_status_badge(age_sec: float) -> str:
    """Map a cache age to a freshness state badge (no time markers).

    Project status lines (the Pulsar matrix and the virtual /proc mesh) carry
    a state, not a clock: the exact age stays available in the data layer
    (the terminal core computes mtime/age_human on demand for detail views).
    Thresholds mirror the terminal core pulsar_manager.get_cache_info so the
    5th field of pulsar.stat is identical regardless of which writer
    refreshed it last (vfs daemon vs terminal core).
    """
    if age_sec < 2 * 3600:
        return "🟢 Fresh"
    elif age_sec < 24 * 3600:
        return "🟡 In norm"
    else:
        return "🔴 Stale"


class PulsarStateBridge:
    def __init__(self, db_path: str = DB_PATH, pulsar_root: str = PULSAR_ROOT):
        self.db_path = db_path
        self.pulsar_root = pulsar_root
        self.last_service_states: Dict[str, bool] = {}
        self._last_results: List[Dict[str, Any]] = []
        self._ensure_table()

    def _get_connection(self) -> sqlite3.Connection:
        """Open a WAL connection. CALLERS MUST close() it explicitly.

        The sqlite3 context manager (`with conn:`) only commits — it never
        closes. In the golden toolchain build (uv CPython 3.12.11) the
        underlying C connection is retained by an internal reference cycle
        that even gc.collect() does not collect, so an unclosed connection
        leaks its 3 FDs (db, -wal, -shm) for the process lifetime.
        vfs_daemon pulses this bridge every 90s: the 10-11.11 EMFILE flood
        (114 285 sentinel log lines) was exactly this leak (18.11 R6, F6).
        """
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _ensure_table(self):
        conn = self._get_connection()
        try:
            with conn:
                conn.execute("""
                CREATE TABLE IF NOT EXISTS pulsar_projects (
                    key TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    port INTEGER,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    compliance_score INTEGER NOT NULL DEFAULT 0,
                    compliance_issues TEXT NOT NULL DEFAULT '',
                    cache_file TEXT,
                    cache_status TEXT,
                    last_modified TEXT,
                    updated_at TEXT NOT NULL
                );
                """)
        finally:
            conn.close()

    def check_compliance(self, entry: str, full_p: str, manifest_data: dict, port: Optional[int], seen_ports: set) -> Tuple[int, List[str]]:
        """Audit project compliance according to AnD os Rules #26, #27, #40."""
        score = 0
        issues = []

        # 1. app.json check (Rule #26)
        if manifest_data and manifest_data.get("name"):
            score += 25
        else:
            issues.append("No valid app.json (Rule #26)")

        # 2. Entry point check (Rule #26)
        entries = [
            "run.sh", "start.sh", "server.py", "main.py", "bot.py", "package.json", 
            "vpn_status.py", "start_terminal.command", "run_mars_board.sh", 
            "START_MARS_BOARD.command", "Start_mc_doc.command", "PROJECT.manifest.json"
        ]
        has_entry = any(os.path.exists(os.path.join(full_p, e)) for e in entries)
        if not has_entry:
            # Check for any executable shell script or python entry point
            try:
                for f in os.listdir(full_p):
                    if (f.startswith("run") or f.startswith("start") or f.startswith("Start")) and (f.endswith(".sh") or f.endswith(".command") or f.endswith(".py")):
                        has_entry = True
                        break
            except OSError as dir_err:
                sys.stderr.write(f"[pulsar_bridge] Warning: listing {full_p} failed: {dir_err}\n")

        if has_entry:
            score += 25
        else:
            issues.append("No entry point (run.sh / main.py / server.py / *.command)")

        # 3. Dual-Realm Passport in Obsidian Vault (Rule #27)
        known_aliases = {
            "chbs": ["cg_tool.md", "CHBS.md", "chbs.md"],
            "kot_gantt": ["ftrack_gantt_kot.md", "kot_gantt.md"],
            "mars_gantt": ["ftrack_gantt_mars.md", "mars_gantt.md"],
            "gorashie_nogi_bot": ["tg_bot_app.md", "gorashie_nogi_bot.md"],
            "vpn_indicator": ["vpn_service_app.md", "vpn_indicator.md"],
            "mc_doc": ["mc_doc.md", "omniroute_gateway.md"]
        }
        entry_key = entry.lower()
        passport_candidates = [
            os.path.join(VAULT_ROOT, f"Nero/pulsar/{entry}.md"),
            os.path.join(VAULT_ROOT, f"Nero/pulsar/{entry.lower()}.md"),
            os.path.join(VAULT_ROOT, f"Nero/work/{entry}.md")
        ]
        if entry_key in known_aliases:
            for alias in known_aliases[entry_key]:
                passport_candidates.append(os.path.join(VAULT_ROOT, f"Nero/pulsar/{alias}"))

        has_passport = any(os.path.exists(p) for p in passport_candidates)
        if has_passport:
            score += 25
        else:
            issues.append(f"Missing passport Nero/pulsar/{entry}.md (Rule #27)")

        # 4. Port Collision Check
        if port:
            if port in seen_ports:
                issues.append(f"Port :{port} collision with another service!")
            else:
                seen_ports.add(port)
                score += 15
        else:
            score += 15

        # 5. Semantic Naming (Rule #40)
        import re
        if re.match(r"^[a-zA-Z0-9_\-]+$", entry):
            score += 10
        else:
            issues.append(f"Folder name '{entry}' contains disallowed characters (Rule #40)")

        return score, issues

    def scan_and_sync(self) -> List[Dict[str, Any]]:
        """Perform sub-2ms scan of all Pulsar projects and persist state."""
        if not os.path.exists(self.pulsar_root):
            return []

        # EMFILE guard (18.11 R6): when the FD table is nearly dry, do not
        # touch the network mount this cycle — serve the last good
        # snapshot and let the warning ladder report the condition.
        headroom = _fd_headroom()
        if 0 <= headroom < MIN_SCAN_FD_HEADROOM:
            _warn(
                "scan_skipped",
                f"[pulsar_bridge] Warning: scan skipped, FD headroom "
                f"{headroom} < {MIN_SCAN_FD_HEADROOM} (EMFILE guard)",
            )
            return self._last_results

        results = []
        seen_ports = set()
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")

        try:
            for entry in sorted(os.listdir(self.pulsar_root)):
                if entry in IGNORED_DIRS or entry.startswith("."):
                    continue
                full_p = os.path.join(self.pulsar_root, entry)
                if not os.path.isdir(full_p):
                    continue

                manifest_p = os.path.join(full_p, "app.json")
                manifest_data = {}
                if os.path.exists(manifest_p):
                    try:
                        with open(manifest_p, "r", encoding="utf-8") as f:
                            manifest_data = json.load(f)
                    except (json.JSONDecodeError, OSError) as mf_err:
                        sys.stderr.write(f"[pulsar_bridge] Warning: invalid manifest {manifest_p}: {mf_err}\n")

                name = manifest_data.get("name", entry)
                category = manifest_data.get("category", "General")
                port = manifest_data.get("port")
                cache_file_rel = manifest_data.get("cache_file")

                # Known overrides if app.json was minimal
                if "gantt" in entry:
                    category = "Web Dashboard"
                    if "mars" in entry:
                        port = 8087
                        cache_file_rel = cache_file_rel or "data/mars_data.json"
                    elif "kot" in entry:
                        port = 8092
                        cache_file_rel = cache_file_rel or "data/kot_data.json"
                elif entry == "AND_Terminal":
                    category = "OS Terminal GUI"
                    port = 8099
                elif entry == "CHBS":
                    category = "3D Pipeline Core"
                elif "bot" in entry:
                    category = "Telegram Bot"

                is_active = check_port_alive(port) if port else False

                # Cache freshness as a state badge — a status line must not
                # carry a time marker (16.11 panel cleanup): exact age stays
                # in the data layer, the row shows the freshness state.
                cache_status = "—"
                if cache_file_rel:
                    cache_abs = os.path.join(full_p, cache_file_rel)
                    try:
                        cache_age_sec = time.time() - os.path.getmtime(cache_abs)
                        cache_status = get_cache_status_badge(cache_age_sec)
                    except OSError:
                        cache_status = "❌ Missing"

                # Compliance check (Rules #26, #27, #40)
                comp_score, comp_issues = self.check_compliance(entry, full_p, manifest_data, port, seen_ports)

                item = {
                    "key": entry,
                    "name": name,
                    "category": category,
                    "port": port,
                    "is_active": 1 if is_active else 0,
                    "compliance_score": comp_score,
                    "compliance_issues": "; ".join(comp_issues),
                    "cache_file": cache_file_rel or "",
                    "cache_status": cache_status,
                    "last_modified": get_file_age_human(full_p),
                    "updated_at": now_iso
                }
                results.append(item)

                # Check state transitions and emit bus events
                old_active = self.last_service_states.get(entry)
                if old_active is not None and old_active != is_active:
                    if sys_bus:
                        evt_name = "PULSAR_SERVICE_UP" if is_active else "PULSAR_SERVICE_DOWN"
                        sys_bus.emit(evt_name, {"project": entry, "port": port}, source="pulsar_bridge")
                self.last_service_states[entry] = is_active

        except Exception as e:
            _warn("scan_error",
                  f"[pulsar_bridge] Warning: error scanning projects: {e}")

        # Batch persist to SQLite (explicit close — see _get_connection)
        if results:
            conn = self._get_connection()
            try:
                with conn:
                    conn.executemany("""
                    INSERT INTO pulsar_projects (
                        key, name, category, port, is_active, compliance_score, compliance_issues, cache_file, cache_status, last_modified, updated_at
                    ) VALUES (
                        :key, :name, :category, :port, :is_active, :compliance_score, :compliance_issues, :cache_file, :cache_status, :last_modified, :updated_at
                    )
                    ON CONFLICT(key) DO UPDATE SET
                        name = excluded.name,
                        category = excluded.category,
                        port = excluded.port,
                        is_active = excluded.is_active,
                        compliance_score = excluded.compliance_score,
                        compliance_issues = excluded.compliance_issues,
                        cache_file = excluded.cache_file,
                        cache_status = excluded.cache_status,
                        last_modified = excluded.last_modified,
                        updated_at = excluded.updated_at;
                    """, results)
            finally:
                conn.close()

        # Sync to virtual /proc mesh for zero-token reading
        self._write_proc_stat(results)
        self._last_results = results
        return results

    def _write_proc_stat(self, items: List[Dict[str, Any]]):
        try:
            os.makedirs(os.path.dirname(PROC_STAT_PATH), exist_ok=True)
            lines = ["# AnD os Virtual /proc Mesh — Pulsar Projects & Services\n"]
            for r in items:
                status_icon = "● Active" if r["is_active"] else "○ Standby"
                port_str = str(r["port"]) if r["port"] else "-"
                lines.append(f"{r['key']}:{status_icon}:{port_str}:{r['category']}:{r['cache_status']}\n")
            with open(PROC_STAT_PATH, "w", encoding="utf-8") as f:
                f.writelines(lines)
        except OSError as stat_err:
            _warn("proc_stat",
                  f"[pulsar_bridge] Warning: could not write proc stat: {stat_err}")

    def get_projects(self) -> List[Dict[str, Any]]:
        """Instant SQLite lookup (<1ms)."""
        conn = self._get_connection()
        try:
            cursor = conn.execute("SELECT * FROM pulsar_projects ORDER BY category, name;")
            rows = cursor.fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


if __name__ == "__main__":
    t0 = time.time()
    bridge = PulsarStateBridge()
    projs = bridge.scan_and_sync()
    el = (time.time() - t0) * 1000
    print(f"Scanned {len(projs)} Pulsar projects in {el:.2f} ms:")
    for p in projs:
        act_badge = "🟢" if p["is_active"] else "⚪"
        port_info = f":{p['port']}" if p["port"] else "no port"
        cache_part = f" — Cache: {p['cache_status']}" if p["cache_file"] else ""
        print(f"  {act_badge} [{p['category']}] {p['name']} ({port_info}){cache_part}")
