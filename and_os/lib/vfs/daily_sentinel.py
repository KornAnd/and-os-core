#!/usr/bin/env python3
"""
daily_sentinel.py — Autonomous Daily System Health & Maintenance Sentinel.
Part of AnD os VFS Subsystem (and_os/lib/vfs/).

Features:
  - 24-hour interval check with idle gate detection.
  - Low-priority background execution (macOS os.nice(19) / QOS_BACKGROUND).
  - Triggers complete Health Grid audit (validate_system.py) non-destructively.
  - Performs SQLite maintenance: WAL checkpoint and vacuum on vfs_state.db.
  - Log hygiene: trims log files if exceeding 10MB limit.
  - Zero-latency impact on main VFS event loop.
"""

import os
import sys
import time
import sqlite3
import subprocess
from datetime import datetime
from typing import Optional, Dict, Any

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
AND_OS_ROOT = os.path.join(VAULT_ROOT, "and_os")
VAR_DIR = os.path.join(AND_OS_ROOT, "var")
# Rule #71 (Vault Purity): maintenance targets the index outside the Vault.
DB_PATH = os.path.join(os.path.expanduser("~/.and_os"), "var", "vfs_state.db")
HEALTH_JSON = os.path.join(VAR_DIR, "system_health.json")
PROC_DIR = os.path.join(VAR_DIR, "proc")
PROC_HEALTH_STAT = os.path.join(PROC_DIR, "health.stat")
LOG_PATH = os.path.join(VAR_DIR, "vfs_daemon.log")

DAILY_INTERVAL_SEC = 86400  # 24 hours
# 25.11 hardening (B1): the hard catch-up horizon. The 13.11 idle gate
# (40 quiet ticks) lets the "daily" run be postponed INDEFINITELY on an
# always-active machine (every quiet window passes, the idle one rarely
# does — observed 25.11: 2 full days of health.stat staleness). Past this
# horizon staleness beats idleness and the run is unconditional.
MAX_STALENESS_SEC = 172800  # 48 hours

try:
    # Daemon mode: and_os/lib is on sys.path (vfs_daemon imports this
    # module as vfs.daily_sentinel).
    from vfs.var_retention import prune_checkpoints, prune_vault_shadow, checkpoint_root
    from vfs.vfs_engine import purge_soft_deleted
except ImportError:
    try:
        # Script mode: the script directory (and_os/lib/vfs) is on sys.path.
        from var_retention import prune_checkpoints, prune_vault_shadow, checkpoint_root
        from vfs_engine import purge_soft_deleted
    except ImportError:
        # Neutral context (test harness): load the siblings from their paths.
        import importlib.util as _ilu
        _vr_spec = _ilu.spec_from_file_location(
            "var_retention", os.path.join(os.path.dirname(__file__), "var_retention.py"))
        _vr_mod = _ilu.module_from_spec(_vr_spec)
        _vr_spec.loader.exec_module(_vr_mod)
        prune_checkpoints = _vr_mod.prune_checkpoints
        prune_vault_shadow = _vr_mod.prune_vault_shadow
        checkpoint_root = _vr_mod.checkpoint_root
        _ve_spec = _ilu.spec_from_file_location(
            "vfs_engine", os.path.join(os.path.dirname(__file__), "vfs_engine.py"))
        _ve_mod = _ilu.module_from_spec(_ve_spec)
        _ve_spec.loader.exec_module(_ve_mod)
        purge_soft_deleted = _ve_mod.purge_soft_deleted


class DailySentinel:
    def __init__(self, db_path: str = DB_PATH, vault_root: str = VAULT_ROOT):
        self.db_path = db_path
        self.vault_root = vault_root
        self.last_run_file = os.path.join(VAR_DIR, "last_daily_audit.ts")
        self.active_worker: Optional[subprocess.Popen] = None

    def get_last_run_timestamp(self) -> float:
        """Retrieve timestamp of the last successful daily audit."""
        if os.path.exists(self.last_run_file):
            try:
                with open(self.last_run_file, "r") as f:
                    return float(f.read().strip())
            except (ValueError, OSError) as err:
                sys.stderr.write(f"[DailySentinel] Warning reading {self.last_run_file}: {err}\n")
        return 0.0

    def record_run_timestamp(self) -> None:
        """Save timestamp of daily audit run."""
        os.makedirs(VAR_DIR, exist_ok=True)
        try:
            with open(self.last_run_file, "w") as f:
                f.write(str(time.time()))
        except OSError as err:
            sys.stderr.write(f"[DailySentinel] Error saving {self.last_run_file}: {err}\n")

    def should_trigger(self, quiet_ticks: int = 40) -> bool:
        """
        Check if 24 hours have passed and system is sufficiently idle.
        quiet_ticks: number of consecutive quiet poll ticks (>= 20 = sustained
        idle; at the daemon's default 30s cadence that is ~10 min of no file
        changes).
        """
        # If worker is currently running, don't trigger new
        if self.active_worker is not None:
            if self.active_worker.poll() is None:
                return False
            else:
                self.active_worker = None

        now = time.time()
        last_ts = self.get_last_run_timestamp()
        elapsed = now - last_ts
        # B1 (25.11): the hard catch-up — staleness beats idleness.
        if elapsed >= MAX_STALENESS_SEC:
            return True
        time_elapsed = elapsed >= DAILY_INTERVAL_SEC
        is_idle = quiet_ticks >= 20  # at least 60 seconds of quiet
        return time_elapsed and is_idle

    def trigger_audit_async(self) -> bool:
        """
        Spawn low-priority detached background process for Health Grid audit and hygiene.
        Runs with os.nice(19) on Unix/macOS to ensure 0% impact on interactive tasks.
        """
        try:
            worker_script = os.path.abspath(__file__)
            self.active_worker = subprocess.Popen(
                [sys.executable, worker_script, "--run-worker"],
                cwd=self.vault_root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True
            )
            self.record_run_timestamp()
            return True
        except Exception as e:
            print(f"[DailySentinel] Error spawning audit worker: {e}")
            return False

    def run_worker_task(self) -> None:
        """Executed inside the detached low-priority worker process."""
        # 1. Lower process priority to idle/background
        try:
            os.nice(19)
        except OSError as err:
            sys.stderr.write(f"[DailySentinel] Notice: could not set nice level: {err}\n")

        start_t = time.time()
        log_entries = []
        log_entries.append(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 🛰️ Starting Daily System Health Sentinel...")

        # 2. Run Health Grid audit (validate_system.py --compact)
        try:
            val_script = os.path.join(AND_OS_ROOT, "bin", "validate_system.py")
            if os.path.exists(val_script):
                res = subprocess.run([sys.executable, val_script, "--compact"], capture_output=True, text=True)
                audit_output = res.stdout.strip()
                log_entries.append(f"  • Health Grid: {audit_output}")
                # Update /proc/health.stat for 0-token instant reading
                os.makedirs(PROC_DIR, exist_ok=True)
                with open(PROC_HEALTH_STAT, "w", encoding="utf-8") as hf:
                    hf.write(f"TIMESTAMP:{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\nSTATUS:{audit_output}\n")
        except Exception as e:
            log_entries.append(f"  • Health Grid failed: {e}")

        # 3. VFS index hygiene: purge aged soft-deleted rows (Rule #72, 17.11)
        #    then WAL checkpoint + vacuum so vfs_state.db cannot grow with
        #    every file ever scanned (VACUUM alone only compacts).
        try:
            if os.path.exists(self.db_path):
                purged = purge_soft_deleted(self.db_path)
                with sqlite3.connect(self.db_path) as conn:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    conn.execute("VACUUM;")
                db_kb = round(os.path.getsize(self.db_path) / 1024, 1)
                log_entries.append(f"  • SQLite Maintenance: vfs_state.db optimized ({db_kb} KB, purged {purged} soft-deleted rows)")
        except Exception as e:
            log_entries.append(f"  • SQLite Maintenance error: {e}")

        # 3b. Task graph hygiene (Rule #72, 17.11): the task index is
        #     append-prone and had no compaction at all - VACUUM it daily.
        try:
            task_db = os.path.join(VAR_DIR, "task_vault.db")
            if os.path.exists(task_db):
                with sqlite3.connect(task_db) as conn:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    conn.execute("VACUUM;")
                task_kb = round(os.path.getsize(task_db) / 1024, 1)
                log_entries.append(f"  • SQLite Maintenance: task_vault.db optimized ({task_kb} KB)")
        except Exception as e:
            log_entries.append(f"  • Task DB Maintenance error: {e}")

        # 4. Log hygiene: trim vfs_daemon.log if > 10MB
        try:
            if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 10 * 1024 * 1024:
                with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                trimmed = lines[-2000:]
                with open(LOG_PATH, "w", encoding="utf-8") as f:
                    f.writelines(trimmed)
                log_entries.append(f"  • Log Hygiene: trimmed vfs_daemon.log to last 2000 lines")
        except Exception as e:
            log_entries.append(f"  • Log Hygiene error: {e}")

        # 5. Var retention: bounded checkpoints + daily shadow sweep (R7)
        try:
            ckpt = prune_checkpoints(checkpoint_root(), keep_latest_n=5)
            shadow = prune_vault_shadow(
                os.path.join(VAR_DIR, "vault_shadow"),
                os.path.join(AND_OS_ROOT, "etc", "vault_shadow.json"))
            log_entries.append(
                f"  • Var Retention: checkpoints -{len(ckpt['removed'])} "
                f"({ckpt['freed_bytes'] // (1024 * 1024)} MB freed), "
                f"shadow -{len(shadow['removed'])}")
            retention_errors = ckpt["errors"] + shadow["errors"]
            if retention_errors:
                log_entries.append(f"  • Var Retention errors: {retention_errors}")
        except Exception as e:
            log_entries.append(f"  • Var Retention error: {e}")

        elapsed = round(time.time() - start_t, 2)
        log_entries.append(f"✅ Daily System Health Sentinel completed in {elapsed}s.")

        # Append summary to vfs_daemon.log
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as lf:
                for le in log_entries:
                    lf.write(le + "\n")
        except OSError as err:
            sys.stderr.write(f"[DailySentinel] Error writing log: {err}\n")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="AnD os Daily Health Sentinel")
    parser.add_argument("--run-worker", action="store_true", help="Internal flag to run worker task")
    parser.add_argument("--force", action="store_true", help="Force immediate execution of daily sentinel")
    args = parser.parse_args()

    sentinel = DailySentinel()
    if args.run_worker or args.force:
        sentinel.run_worker_task()
        if args.force:
            # A forced run must persist its own timestamp, otherwise the
            # sentinel re-fires in the next quiet window (13.11 R3).
            sentinel.record_run_timestamp()
    else:
        last = sentinel.get_last_run_timestamp()
        if last:
            dt = datetime.fromtimestamp(last).strftime('%Y-%m-%d %H:%M:%S')
            print(f"Daily Sentinel last run: {dt}")
        else:
            print("Daily Sentinel has not run yet.")
