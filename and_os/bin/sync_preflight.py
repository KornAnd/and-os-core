#!/usr/bin/env python3
"""
sync_preflight.py — Pre-flight scanner of changes and structure synchronizer of AnD os.
Rule #47: Pre-Flight Context & Cross-Chat Delta Synchronization Gate.

Scans:
1. New and modified files in the Obsidian Vault and Pulsar over the last N hours.
2. The delta between and_os/opt/terminal and WORK/pulsar/AND_Terminal (terminal code).
3. The freshness of the state files in and_os/proc/.
4. A compact summary report (<300 tokens) for the agent before launching a task.
"""

import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
import time
import json
import shutil
from typing import Dict, List, Any

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
AND_OS_ROOT = os.path.join(VAULT_ROOT, "and_os")
try:
    from and_os.lib.core.root_config import resolve_pulsar_root
    PULSAR_ROOT = resolve_pulsar_root() or os.path.expanduser("./pulsar")
except Exception:
    PULSAR_ROOT = os.path.expanduser("./pulsar")

IGNORE_SUBSTR = [
    ".git", "__pycache__", "node_modules", ".cache", ".tmp.drive",
    ".space/context.mdb", ".DS_Store", "vault_shadow", "backups", "checkpoints",
    "trash_archive", ".trash"
]

def scan_recent_modifications(hours: float = 12.0) -> Dict[str, List[Dict[str, Any]]]:
    """Scans recently modified files across all the key spaces."""
    now = time.time()
    cutoff = now - (hours * 3600)
    results = {
        "terminal": [],
        "pulsar": [],
        "and_os": [],
        "vault_projects": []
    }

    scan_targets = [
        (os.path.join(PULSAR_ROOT, "AND_Terminal"), "terminal"),
        (PULSAR_ROOT, "pulsar"),
        (AND_OS_ROOT, "and_os"),
        (VAULT_ROOT, "vault_projects")
    ]

    seen_paths = set()

    for base_dir, cat in scan_targets:
        if not os.path.exists(base_dir):
            continue
        for root, dirs, files in os.walk(base_dir):
            if any(ign in root for ign in IGNORE_SUBSTR):
                continue
            for f in files:
                full_p = os.path.join(root, f)
                if full_p in seen_paths:
                    continue
                if any(ign in f for ign in IGNORE_SUBSTR):
                    continue
                try:
                    mtime = os.path.getmtime(full_p)
                    if mtime >= cutoff:
                        seen_paths.add(full_p)
                        dt_min = round((now - mtime) / 60, 1)
                        rel_p = os.path.relpath(full_p, VAULT_ROOT if cat != "pulsar" else PULSAR_ROOT)
                        results[cat].append({
                            "file": os.path.basename(full_p),
                            "rel_path": rel_p,
                            "min_ago": dt_min,
                            "size_bytes": os.path.getsize(full_p)
                        })
                except OSError as e:
                    sys.stderr.write(f"[sync_preflight] Warning inspecting {full_p}: {e}\n")

    for k in results:
        results[k].sort(key=lambda x: x["min_ago"])
    return results

def sync_terminal_delta() -> List[str]:
    """Synchronizes the Terminal delta between Pulsar and and_os/opt/terminal by mtime."""
    src = os.path.join(PULSAR_ROOT, "AND_Terminal")
    dst = os.path.join(AND_OS_ROOT, "opt/terminal")
    if not (os.path.exists(src) and os.path.exists(dst)):
        return []

    synced = []
    # Check Pulsar -> and_os
    for root, dirs, files in os.walk(src):
        if any(ign in root for ign in IGNORE_SUBSTR):
            continue
        for f in files:
            if any(ign in f for ign in IGNORE_SUBSTR):
                continue
            src_f = os.path.join(root, f)
            rel = os.path.relpath(src_f, src)
            dst_f = os.path.join(dst, rel)
            
            # If src newer than dst, update dst
            if not os.path.exists(dst_f) or os.path.getmtime(src_f) > os.path.getmtime(dst_f) + 1.0:
                os.makedirs(os.path.dirname(dst_f), exist_ok=True)
                shutil.copy2(src_f, dst_f)
                synced.append(f"Pulsar -> and_os: {rel}")
            # If dst newer than src (and not CONTEXT.md)
            elif rel != "CONTEXT.md" and os.path.getmtime(dst_f) > os.path.getmtime(src_f) + 1.0:
                os.makedirs(os.path.dirname(src_f), exist_ok=True)
                shutil.copy2(dst_f, src_f)
                synced.append(f"and_os -> Pulsar: {rel}")

    return synced

def write_preflight_stamp(hours: float) -> None:
    """Writes the freshness stamp of the last full preflight (F-6, 20.11).

    The runtime probe reports its age in Grid details (informational).
    Channel is registered in and_os/etc/var_retention.json (Rule #72).
    """
    stamp_path = os.path.join(os.path.expanduser("~"), ".and_os", "var", "preflight_state.json")
    payload = json.dumps(
        {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "epoch": int(time.time()), "hours_window": hours},
        ensure_ascii=False)
    try:
        os.makedirs(os.path.dirname(stamp_path), exist_ok=True)
        tmp_path = stamp_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as sf:
            sf.write(payload)
        os.replace(tmp_path, stamp_path)
    except OSError as e:
        sys.stderr.write(f"[sync_preflight] Warning writing preflight stamp: {e}\n")


def generate_preflight_summary(hours: float = 12.0) -> Dict[str, Any]:
    """Generates a concise state summary for the agent."""
    synced = sync_terminal_delta()
    mods = scan_recent_modifications(hours)
    
    total_recent = sum(len(v) for v in mods.values())
    
    return {
        "status": "READY",
        "synced_terminal_files": synced,
        "recent_modifications_count": total_recent,
        "hot_files": {
            "terminal": [f["rel_path"] for f in mods["terminal"][:5]],
            "pulsar_apps": [f["rel_path"] for f in mods["pulsar"][:5]],
            "and_os_core": [f["rel_path"] for f in mods["and_os"][:5]],
            "vault": [f["rel_path"] for f in mods["vault_projects"][:5]]
        }
    }

# Rule №41 collision scan: machine-generated channels are historical
# artifacts, not local rules — excluded by directory name.
RULE_COLLISION_EXCLUDE_DIRS = {".git", "node_modules", ".archive", ".trash",
                               "dev_snapshots", "vault_shadow", ".venv"}
RULE_COLLISION_PATTERNS = ("rm -rf", "git push --force", "no tests",
                           "ignore rules")


def _is_rule_file(name: str) -> bool:
    """Rule #41 target: a local rule file (not the canonical rules.md corpus)."""
    fl = name.lower()
    if fl in (".windsurfrules", ".cursorrules"):
        return True
    return "rule" in fl and fl.endswith(".md") and name != "rules.md"


def _scan_rule_file(path: str, vault_root: str) -> List[tuple]:
    """Returns [(relpath, line, pattern)] hits found in one rule file."""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as rf:
            lines = rf.readlines()
    except OSError as err:
        sys.stderr.write(
            f"[sync_preflight] warning checking rules in {path}: {err}\n")
        return []
    rel = os.path.relpath(path, vault_root)
    return [(rel, lineno, pat)
            for lineno, line in enumerate(lines, 1)
            for pat in RULE_COLLISION_PATTERNS
            if pat in line.lower()]


def scan_rule_collisions(vault_root: str) -> List[tuple]:
    """Rule #41: scan local rule files for forbidden directive patterns.

    Returns [(relpath, line, pattern), ...] — every collision carries its
    location so the preflight warning is diagnosable (24.11 anchor audit
    F2: the previous count-only output was undiagnosable).
    """
    collisions: List[tuple] = []
    for root, dirs, files in os.walk(vault_root):
        dirs[:] = [d for d in dirs if d not in RULE_COLLISION_EXCLUDE_DIRS]
        for f in files:
            if not _is_rule_file(f):
                continue
            collisions.extend(
                _scan_rule_file(os.path.join(root, f), vault_root))
    return collisions


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Pre-flight delta scanner & synchronizer")
    parser.add_argument("--hours", type=float, default=12.0, help="Hours window (default: 12.0)")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--sync-only", action="store_true", help="Run sync only")
    args = parser.parse_args()

    if args.sync_only:
        synced = sync_terminal_delta()
        print(f"Synced {len(synced)} files.")
        for s in synced:
            print(f"  • {s}")
        return

    summary = generate_preflight_summary(args.hours)
    write_preflight_stamp(args.hours)

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("=== 🛰️ PRE-FLIGHT DELTA & STRUCTURE SCAN (Rule №47) ===")
        if summary["synced_terminal_files"]:
            print(f"🔄 Terminal files synchronized: {len(summary['synced_terminal_files'])}")
            for s in summary["synced_terminal_files"]:
                print(f"   • {s}")
        else:
            print("🟢 Terminal synchronized: the delta between Pulsar and and_os/opt/terminal is zero.")

        print(f"📊 Total files modified in {args.hours}h: {summary['recent_modifications_count']}")
        for cat, flist in summary["hot_files"].items():
            if flist:
                print(f"  📁 {cat}: {', '.join(flist)}")
        
        # Rule №41: Scoped Rules Consistency Gate Check
        collisions = scan_rule_collisions(VAULT_ROOT)
        if not collisions:
            print("⚖️ Module and chat rules are aligned with the Global Kernel (Rule #41: PASS).")
        else:
            print(f"⚠️ WARNING: {len(collisions)} collisions found in the local rules (Rule #41: WARN):")
            for rel, ln, pat in collisions:
                print(f"   • {rel}:{ln} — {pat!r}")

        # Rule №54: Holistic Component Binding Check (<5ms)
        skills_dir = os.path.join(AND_OS_ROOT, "lib/skills")
        routing_file = os.path.join(skills_dir, "ROUTING.md")
        if os.path.exists(routing_file) and os.path.exists(skills_dir):
            try:
                with open(routing_file, "r", encoding="utf-8") as rf:
                    rtxt = rf.read()
                active_skills = [d for d in os.listdir(skills_dir) if os.path.isdir(os.path.join(skills_dir, d)) and not d.startswith(".") and d not in ["scripts", "references"]]
                orphans = [s for s in active_skills if s not in rtxt]
                if not orphans:
                    print(f"🔗 Component connectivity: 100% (all {len(active_skills)} skills and modules are connected to the kernel, Rule #54: PASS).")
                else:
                    print(f"⚠️ WARNING: {len(orphans)} isolated skills detected: {orphans} (Rule #54: WARN)!")
            except (KeyError, TypeError, OSError) as e:
                sys.stderr.write(f"[sync_preflight] Warning inspecting orphans: {e}\n")
        print("==========================================================")

if __name__ == "__main__":
    main()
