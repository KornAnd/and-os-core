#!/usr/bin/env python3
"""
var_compact — T3 data-zone compactor CLI (R17, 24.11, the operator GO).

Dispatcher over and_os/lib/var_compaction.py. Registered daily in
etc/services.json (03:30); Rule #72 channels: dev_flow_snapshots,
vault_root_archive, scratch, devflow_session_state, and (25.11 deep
audit, s6, F-D1/F-D3/F-D8): var_locks (zero-byte flock token sweep +
cap), vault_trash (cap in MB, eviction to the home trash), home_trash
(terminal: over-cap alert, never auto-delete), home_run_state (dead-pid
sweep). Every eviction is a relocation (Rule #53): Vault channels ->
<vault>/.trash/, the devflow session state -> ~/.and_os/var/archive/
devflow/, the .trash overflow -> ~/.and_os/trash/.

Usage:
  var_compact.py <dev-snapshots|archive|scratch|devflow-state|all>
                 [--dry-run] [--json] [--vault PATH] [--trash PATH]
"""
import argparse
import json
import os
import sys

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
sys.path.insert(0, os.path.join(VAULT_ROOT, "and_os", "lib"))

from var_compaction import (  # noqa: E402
    prune_dev_snapshots, prune_archive, guard_scratch, prune_devflow_state,
    sweep_locks, evict_trash, sweep_run_pids, prune_blockout_builds)

DEVFLOW_ROOT = os.path.expanduser(
    os.path.join("~", ".and_os", "var", "devflow"))
DEVFLOW_ARCHIVE = os.path.expanduser(
    os.path.join("~", ".and_os", "var", "archive", "devflow"))
HOME_RUN_DIR = os.path.expanduser(os.path.join("~", ".and_os", "var", "run"))
HOME_TRASH_DIR = os.path.expanduser(os.path.join("~", ".and_os", "trash"))


def find_legacy_session_roots(vault_root: str) -> list:
    """Directories holding a legacy .dev_session.json singleton.

    The pre-R17 CWD singleton layout; scanned with a depth limit and the
    machine zones excluded. The parallel dev sessions' legacy files must
    keep protecting their own snapshots until they finish.
    """
    roots = []
    skip = {".trash", ".venv", "venv", "node_modules", "__pycache__",
            ".archive"}
    for root, dirs, files in os.walk(vault_root):
        rel = os.path.relpath(root, vault_root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth > 4:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d not in skip]
        if ".dev_session.json" in files:
            roots.append(root)
    return roots


def run_all(args) -> dict:
    trash = args.trash or os.path.join(args.vault, ".trash")
    snap_dir = args.snapshots or os.path.join(
        args.vault, "and_os", "var", "dev_snapshots")
    archive = args.archive or os.path.join(args.vault, ".archive")
    scratch = args.scratch or os.path.join(
        args.vault, "and_os", "var", "scratch")
    devflow_root = args.devflow_root or DEVFLOW_ROOT
    devflow_archive = (os.path.normpath(os.path.join(
        args.devflow_root, "..", "archive", "devflow"))
        if args.devflow_root else DEVFLOW_ARCHIVE)
    legacy_roots = find_legacy_session_roots(args.vault)
    session_roots = [devflow_root] + legacy_roots
    locks_dir = args.locks_dir or os.path.join(
        args.vault, "and_os", "var", "locks")
    run_dir = args.run_dir or HOME_RUN_DIR
    home_trash = args.home_trash or HOME_TRASH_DIR
    # One code path for real and dry runs (the dry_run flag only swaps
    # relocation for a report — no duplicated logic, no drift).
    results = {
        "dev_snapshots": prune_dev_snapshots(
            snap_dir, session_roots, trash,
            keep_finished=args.keep_snapshots, dry_run=args.dry_run),
        "archive": prune_archive(archive, trash, keep=args.keep_archive,
                                 dry_run=args.dry_run),
        "scratch": guard_scratch(scratch, trash, cap=args.scratch_cap,
                                 dry_run=args.dry_run),
        "devflow_state": prune_devflow_state(
            devflow_root, devflow_archive,
            max_age_days=args.devflow_max_age, dry_run=args.dry_run,
            legacy_roots=legacy_roots),
        # 25.11 deep audit (s6): the L1.6 channel gaps (F-D1/F-D3/F-D8)
        "locks": sweep_locks(
            locks_dir, trash, max_age_days=args.locks_max_age,
            cap=args.locks_cap, dry_run=args.dry_run),
        "trash": evict_trash(
            trash, home_trash, max_bytes=args.trash_cap_mb * 1024 * 1024,
            home_max_bytes=args.home_trash_cap_mb * 1024 * 1024,
            dry_run=args.dry_run),
        "run": sweep_run_pids(
            run_dir, home_trash, max_age_hours=args.run_max_age,
            dry_run=args.dry_run),
        # 04.12 (CGW-Blockout, SPEC_CGW_BLOCKOUT DoD(d)): keep the newest
        # `keep` blockout builds per asset + the promoted golden/ (Rule #72
        # channel cg_blockout_artifacts, registered before the first write)
        "blockout": prune_blockout_builds(
            args.blockout_root or os.path.join(
                args.vault, "and_os", "var", "cg_pipeline"),
            trash, keep=args.blockout_keep, dry_run=args.dry_run),
    }
    relocated_total = (
        sum(len(r["relocated"]) for r in results.values())
        if not args.dry_run else
        sum(len(r.get("would_relocate", [])) for r in results.values()))
    return {"dry_run": args.dry_run, "relocated_total": relocated_total,
            "results": results}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="T3 data-zone compactor (R17, relocation only)")
    parser.add_argument("command",
                        choices=["dev-snapshots", "archive", "scratch",
                                 "devflow-state", "locks", "trash", "run",
                                 "blockout", "all"])
    parser.add_argument("--dry-run", action="store_true",
                        help="Report the keep/relocate sets without moving")
    parser.add_argument("--json", action="store_true",
                        help="Machine-readable output")
    parser.add_argument("--vault", default=VAULT_ROOT,
                        help="Vault root (default: derived from script path)")
    parser.add_argument("--trash", default=None,
                        help="Relocation target (default: <vault>/.trash/)")
    parser.add_argument("--snapshots", default=None,
                        help="Snapshot dir override (testing)")
    parser.add_argument("--archive", default=None,
                        help=".archive dir override (testing)")
    parser.add_argument("--scratch", default=None,
                        help="Scratch dir override (testing)")
    parser.add_argument("--devflow-root", default=None,
                        help="Per-session state root override (testing)")
    parser.add_argument("--keep-snapshots", type=int, default=10)
    parser.add_argument("--keep-archive", type=int, default=5)
    parser.add_argument("--scratch-cap", type=int, default=20)
    parser.add_argument("--devflow-max-age", type=int, default=30)
    # 25.11 deep audit (s6): the L1.6 channel-gap enforcement knobs
    parser.add_argument("--locks-dir", default=None,
                        help="Lock-token dir override (default: <vault>/and_os/var/locks)")
    parser.add_argument("--locks-max-age", type=int, default=7,
                        help="Zero-byte lock-token age in days before sweep (default: 7)")
    parser.add_argument("--locks-cap", type=int, default=100,
                        help="Max lock tokens kept (default: 100)")
    parser.add_argument("--run-dir", default=None,
                        help="Run-token dir override (default: ~/.and_os/var/run)")
    parser.add_argument("--run-max-age", type=int, default=24,
                        help="Dead-pid token age in hours before sweep (default: 24)")
    parser.add_argument("--trash-cap-mb", type=int, default=500,
                        help="Vault .trash cap in MB (default: 500)")
    parser.add_argument("--home-trash-cap-mb", type=int, default=200,
                        help="Home ~/.and_os/trash advisory cap in MB (default: 200)")
    parser.add_argument("--home-trash", default=None,
                        help="Home trash override (default: ~/.and_os/trash)")
    parser.add_argument("--blockout-root", default=None,
                        help="cg_pipeline state root override "
                             "(default: <vault>/and_os/var/cg_pipeline)")
    parser.add_argument("--blockout-keep", type=int, default=5,
                        help="Blockout builds kept per asset (default: 5; "
                             "the promoted golden/ is never evicted)")
    args = parser.parse_args()

    report = run_all(args)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        for zone, r in report["results"].items():
            moved = r.get("would_relocate", r.get("relocated", []))
            print(f"[var_compact] {zone}: kept={len(r.get('kept', []))} "
                  f"{('would relocate' if args.dry_run else 'relocated')}="
                  f"{len(moved)} errors={len(r['errors'])}")
            for e in r["errors"]:
                print(f"    ! {e}")
    return 1 if any(r["errors"] for r in report["results"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
