#!/usr/bin/env python3
"""
checkpoint_manager.py - APFS CoW & Git State Checkpoint Engine for AnD os.
Combines Apple File System copy-on-write cloning (instant; disk space is
shared with the source until writes diverge) with Git SHA and working-tree
delta analysis. Rollback restores the files present in the snapshot — it
does NOT cover changes outside the vault or untracked external state.

Commands:
  create <name>   - Take instant CoW snapshot and record git delta
  verify <name>   - Compare current workspace with named checkpoint
  list            - Show active checkpoints and metadata
  rollback <name> - Restore workspace files from CoW snapshot
  clear           - Remove old checkpoints (keeps last N)

Storage (19.11.2026): ~/.and_os/checkpoints — OUTSIDE the vault, so snapshots
do not appear as nodes in the Obsidian graph. Override: AND_OS_CHECKPOINT_ROOT.
"""

import os
import sys
import json
import time
import ctypes
import shutil
import argparse
import subprocess
from typing import Dict, Any, List, Optional

sys.dont_write_bytecode = True

# SSoT for the store location lives in the VFS layer (19.11.2026 migration)
_LIB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)
from vfs.var_retention import checkpoint_root  # noqa: E402

# Load native macOS clonefile syscall
try:
    libc = ctypes.cdll.LoadLibrary("/usr/lib/libSystem.B.dylib")
    _clonefile = libc.clonefile
    _clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    _clonefile.restype = ctypes.c_int
except Exception:
    _clonefile = None


class CheckpointError(Exception):
    """Fail-closed checkpoint operation error (C16 self-reference guard)."""


def apfs_cow_clone(src: str, dst: str) -> bool:
    """Performs instant APFS Copy-on-Write clone of file or directory."""
    src_abs = os.path.abspath(src)
    dst_abs = os.path.abspath(dst)
    if dst_abs == src_abs or dst_abs.startswith(src_abs + os.sep):
        # C16: a destination nested inside the source makes the clone
        # self-referencing (the tree would capture its own snapshot).
        raise CheckpointError(
            f"Refusing self-referencing clone: destination '{dst_abs}' "
            f"is inside source '{src_abs}'"
        )
    if os.path.exists(dst):
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        else:
            os.remove(dst)

    if _clonefile:
        res = _clonefile(src.encode("utf-8"), dst.encode("utf-8"), 0)
        if res == 0:
            return True

    # Fallback to copytree/copy2 if not APFS or syscall failed
    if os.path.isdir(src):
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return True


class CheckpointManager:
    def __init__(self, vault_root: str):
        self.vault_root = os.path.abspath(vault_root)
        # The store lives outside the vault (Obsidian graph hygiene, 19.11.2026);
        # SSoT resolver: vfs.var_retention.checkpoint_root.
        self.storage_dir = checkpoint_root()
        self.metadata_file = os.path.join(self.storage_dir, "checkpoints.json")
        os.makedirs(self.storage_dir, exist_ok=True)

    def _reject_self_referencing_target(self, target: str, src: str, dst: str) -> None:
        """C16: a target that contains the checkpoint storage makes the clone
        self-referencing (dst nested inside src). The store would then capture
        its own snapshot recursively (15 GB nesting incident). Fail closed
        before any clone, with an explicit fine-grained remedy."""
        src_abs = os.path.abspath(src)
        dst_abs = os.path.abspath(dst)
        storage_abs = os.path.abspath(self.storage_dir)
        if (
            dst_abs == src_abs
            or dst_abs.startswith(src_abs + os.sep)
            or storage_abs == src_abs
            or storage_abs.startswith(src_abs + os.sep)
        ):
            if os.path.abspath(self.storage_dir).startswith(self.vault_root + os.sep):
                rel_storage = os.path.relpath(self.storage_dir, self.vault_root)
            else:
                rel_storage = self.storage_dir
            raise CheckpointError(
                f"Target '{target}' is self-referencing: it contains the checkpoint "
                f"storage ({rel_storage}), so the clone would nest the store inside "
                f"itself. Use fine-grained targets instead, e.g.: "
                "and_os/bin, and_os/lib, and_os/etc, and_os/opt, and_os/sbin, and_os/docs."
            )

    def _load_metadata(self) -> Dict[str, Any]:
        if os.path.exists(self.metadata_file):
            try:
                with open(self.metadata_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, json.JSONDecodeError) as err:
                sys.stderr.write(f"[checkpoint_manager] Notice: the metadata is unreadable: {err}\n")
        return {"checkpoints": []}

    def _save_metadata(self, data: Dict[str, Any]):
        with open(self.metadata_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def _get_git_info(self) -> Dict[str, Any]:
        info = {"sha": "SOVEREIGN_VAULT", "branch": "MAIN", "dirty_files": []}
        git_dir = os.path.join(self.vault_root, ".git")
        if os.path.exists(git_dir):
            try:
                p_sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=self.vault_root, stdout=subprocess.PIPE, text=True)
                if p_sha.returncode == 0:
                    info["sha"] = p_sha.stdout.strip()
                p_br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=self.vault_root, stdout=subprocess.PIPE, text=True)
                if p_br.returncode == 0:
                    info["branch"] = p_br.stdout.strip()
                p_st = subprocess.run(["git", "status", "--porcelain"], cwd=self.vault_root, stdout=subprocess.PIPE, text=True)
                if p_st.returncode == 0:
                    info["dirty_files"] = [line[3:].strip() for line in p_st.stdout.splitlines() if len(line) > 3]
            except (OSError, subprocess.SubprocessError) as err:
                sys.stderr.write(f"[checkpoint_manager] Notice: the git info was unavailable: {err}\n")
        return info

    def create(self, name: str, targets: Optional[List[str]] = None) -> Dict[str, Any]:
        t0 = time.time()
        meta = self._load_metadata()
        git_info = self._get_git_info()

        safe_name = name.replace(" ", "_").replace("/", "-")
        snap_dir = os.path.join(self.storage_dir, safe_name)
        os.makedirs(snap_dir, exist_ok=True)

        target_dirs = targets or [
            "and_os/bin",
            "and_os/lib",
            "and_os/etc",
            "and_os/opt",
            "and_os/docs",
            "and_os/sbin",
            "Nero/xcode"
        ]
        cloned_paths = []
        try:
            for td in target_dirs:
                src = os.path.join(self.vault_root, td)
                if os.path.exists(src):
                    dst = os.path.join(snap_dir, td.replace("/", "__"))
                    self._reject_self_referencing_target(td, src, dst)
                    if apfs_cow_clone(src, dst):
                        cloned_paths.append(td)
        except CheckpointError:
            # C16: leave no empty snap skeleton behind a rejected target
            if os.path.isdir(snap_dir) and not os.listdir(snap_dir):
                shutil.rmtree(snap_dir, ignore_errors=True)
            raise

        elapsed = round(time.time() - t0, 3)

        cp_record = {
            "name": name,
            "safe_name": safe_name,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "timestamp": time.time(),
            "git_sha": git_info["sha"],
            "git_branch": git_info["branch"],
            "dirty_count": len(git_info["dirty_files"]),
            "cloned_targets": cloned_paths,
            "elapsed_seconds": elapsed
        }

        # Replace existing or append
        existing_idx = next((i for i, c in enumerate(meta["checkpoints"]) if c["name"] == name), -1)
        if existing_idx >= 0:
            meta["checkpoints"][existing_idx] = cp_record
        else:
            meta["checkpoints"].insert(0, cp_record)

        self._save_metadata(meta)
        return cp_record

    def _diff_tree(self, original_dir: str, cloned_dir: str) -> tuple:
        """Collects the (added, modified) files of original_dir against the snapshot."""
        added = []
        modified = []
        for root, _, files in os.walk(original_dir):
            if any(ig in root for ig in [".git", "var/checkpoints", "__pycache__"]):
                continue
            for f in files:
                curr_file = os.path.join(root, f)
                rel = os.path.relpath(curr_file, original_dir)
                snap_file = os.path.join(cloned_dir, rel)
                if os.path.exists(snap_file):
                    try:
                        if os.path.getmtime(curr_file) != os.path.getmtime(snap_file):
                            modified.append(os.path.relpath(curr_file, self.vault_root))
                    except OSError as err:
                        sys.stderr.write(f"[checkpoint_manager] Notice: the mtime of the {rel} was unavailable: {err}\n")
                else:
                    added.append(os.path.relpath(curr_file, self.vault_root))
        return added, modified

    def verify(self, name: str) -> Dict[str, Any]:
        meta = self._load_metadata()
        record = next((c for c in meta["checkpoints"] if c["name"] == name), None)
        if not record:
            return {"error": f"Checkpoint '{name}' not found"}

        current_git = self._get_git_info()
        snap_dir = os.path.join(self.storage_dir, record["safe_name"])

        # Check file deltas across cloned targets
        modified = []
        added = []
        for target in record["cloned_targets"]:
            original_dir = os.path.join(self.vault_root, target)
            cloned_dir = os.path.join(snap_dir, target.replace("/", "__"))
            if os.path.exists(original_dir) and os.path.exists(cloned_dir):
                target_added, target_modified = self._diff_tree(original_dir, cloned_dir)
                added.extend(target_added)
                modified.extend(target_modified)

        return {
            "checkpoint_name": name,
            "created_at": record["created_at"],
            "baseline_sha": record["git_sha"],
            "current_sha": current_git["sha"],
            "sha_match": record["git_sha"] == current_git["sha"],
            "files_added": added,
            "files_modified": modified,
            "total_deltas": len(added) + len(modified)
        }

    def rollback(self, name: str) -> Dict[str, Any]:
        meta = self._load_metadata()
        record = next((c for c in meta["checkpoints"] if c["name"] == name), None)
        if not record:
            return {"error": f"Checkpoint '{name}' not found"}

        snap_dir = os.path.join(self.storage_dir, record["safe_name"])
        restored = []
        for target in record["cloned_targets"]:
            src_snap = os.path.join(snap_dir, target.replace("/", "__"))
            dst_live = os.path.join(self.vault_root, target)
            if os.path.exists(src_snap):
                if apfs_cow_clone(src_snap, dst_live):
                    restored.append(target)

        return {
            "checkpoint_name": name,
            "status": "RESTORED",
            "restored_targets": restored
        }

    def list_checkpoints(self) -> List[Dict[str, Any]]:
        meta = self._load_metadata()
        return meta.get("checkpoints", [])

    def clear(self, keep_last: int = 5, names: Optional[List[str]] = None) -> int:
        """Removes checkpoints by name (audit R4, P6) or, legacy, keeps only
        the keep_last freshest. Returns the number of removed checkpoints."""
        meta = self._load_metadata()
        cps = meta.get("checkpoints", [])
        if names:
            to_remove = [c for c in cps if c.get("name") in names]
            meta["checkpoints"] = [c for c in cps if c.get("name") not in names]
        elif len(cps) > keep_last:
            to_remove = cps[keep_last:]
            meta["checkpoints"] = cps[:keep_last]
        else:
            return 0
        for r in to_remove:
            snap_dir = os.path.join(self.storage_dir, r["safe_name"])
            if os.path.exists(snap_dir):
                shutil.rmtree(snap_dir)
        if to_remove:
            self._save_metadata(meta)
        return len(to_remove)


def main() -> None:
    parser = argparse.ArgumentParser(description="AnD os APFS CoW & Git Checkpoint Engine")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # create
    p_c = subparsers.add_parser("create", help="Create an instant APFS CoW snapshot")
    p_c.add_argument("name", help="Checkpoint name")
    p_c.add_argument("--targets", nargs="*", help="Target subcatalogs to clone")

    # verify
    p_v = subparsers.add_parser("verify", help="Verify the delta since the checkpoint")
    p_v.add_argument("name", help="Checkpoint name")

    # rollback
    p_r = subparsers.add_parser("rollback", help="Roll the state back to the checkpoint")
    p_r.add_argument("name", help="Checkpoint name")

    # list
    subparsers.add_parser("list", help="List of active checkpoints")

    # clear
    p_cl = subparsers.add_parser("clear", help="Clear old checkpoints")
    p_cl.add_argument("--keep", type=int, default=5, help="How many latest snapshots to keep")
    p_cl.add_argument("--name", action="append", default=None, metavar="NAME",
                      help="Remove specific checkpoints by name (repeatable; audit R4, P6)")

    args = parser.parse_args()
    vault_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
    mgr = CheckpointManager(vault_root)

    if args.subcommand == "create":
        try:
            res = mgr.create(args.name, targets=args.targets)
        except CheckpointError as err:
            print(f"❌ {err}", file=sys.stderr)
            sys.exit(1)
        print(f"✅ Checkpoint '{res['name']}' created in {res['elapsed_seconds']}s (Git SHA: {res['git_sha']}, Targets: {', '.join(res['cloned_targets'])})")
    elif args.subcommand == "verify":
        res = mgr.verify(args.name)
        if "error" in res:
            print(f"❌ {res['error']}", file=sys.stderr)
            sys.exit(1)
        print(f"🔍 CHECKPOINT DELTA: {res['checkpoint_name']} ({res['created_at']})")
        print(f"  • Git Baseline SHA : {res['baseline_sha']} -> Current: {res['current_sha']}")
        print(f"  • Files Modified   : {len(res['files_modified'])}")
        print(f"  • Files Added      : {len(res['files_added'])}")
        if res["files_modified"]:
            for f in res["files_modified"][:5]:
                print(f"     ~ {f}")
        if res["files_added"]:
            for f in res["files_added"][:5]:
                print(f"     + {f}")
    elif args.subcommand == "rollback":
        res = mgr.rollback(args.name)
        if "error" in res:
            print(f"❌ {res['error']}", file=sys.stderr)
            sys.exit(1)
        print(f"🔄 Checkpoint '{res['checkpoint_name']}' successfully restored targets: {', '.join(res['restored_targets'])}")
    elif args.subcommand == "list":
        cps = mgr.list_checkpoints()
        if not cps:
            print("ℹ️ No active checkpoints.")
        else:
            print(f"📋 ACTIVE CHECKPOINTS ({len(cps)}):")
            for c in cps:
                print(f"  • [{c['created_at']}] {c['name']:<20} | SHA: {c['git_sha']} | Cloned: {', '.join(c['cloned_targets'])}")
    elif args.subcommand == "clear":
        removed = mgr.clear(keep_last=args.keep, names=args.name)
        print(f"🧹 Outdated checkpoints removed: {removed}")


if __name__ == "__main__":
    main()
