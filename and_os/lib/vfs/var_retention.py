"""
var_retention.py — Bounded retention for the and_os/var runtime zones.
Part of AnD os VFS Subsystem (and_os/lib/vfs/).

Policy (13.11 kernel audit, findings F-G/F-H, decision R7;
bounded in Audit R5, decision R4, 2026-11-16):
  - Checkpoints (~/.and_os/checkpoints; env AND_OS_CHECKPOINT_ROOT):
    pre-release-* release anchors
    (official release marks) are kept; version anchors (v<digit>-*)
    keep the newest keep_latest_version_anchors by mtime; the newest
    keep_latest_n working checkpoints survive. Everything else is
    deleted. Limits come from the declarative config
    and_os/etc/var_retention.json (Rule #52). Checkpoints are
    regenerable safety copies, not an archive: long-term history
    lives in the release ledger and the enterprise backup.
  - Vault shadow (and_os/var/vault_shadow): the vault_shadow.json policy
    (max_age_days, max_snapshots_per_target) is enforced on a daily
    sweep, closing the gap that the per-creation auto-prune leaves when
    no new shadow is created for a long time.

Both pruners take their target paths as parameters (unit-testable), are
safe on missing paths, and never raise: failures are reported in the
returned summary dict (zero silent exceptions).
"""
import json
import os
import re
import shutil
import time
from typing import Any, Dict, List, Optional

# Anchor patterns: pre-release-* = official release marks (always kept);
# v<digit>-* = version anchors (bounded to the newest N, Audit R5).
RELEASE_ANCHOR_RE = re.compile(r"^pre-release-")
VERSION_ANCHOR_RE = re.compile(r"^v\d")
DEFAULT_RETENTION = {"keep_latest_n": 5, "keep_latest_version_anchors": 5}


def checkpoint_root() -> str:
    """SSoT for the checkpoint store location (migrated 19.11.2026).

    The store lives OUTSIDE the Obsidian vault: snapshots stored in
    and_os/var/checkpoints were indexed by Obsidian as vault notes and
    fragmented the graph view (2372 isolated nodes). Override with
    the AND_OS_CHECKPOINT_ROOT env var.
    """
    env = os.environ.get("AND_OS_CHECKPOINT_ROOT")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.abspath(os.path.expanduser(os.path.join("~", ".and_os", "checkpoints")))


def _load_retention_config() -> Dict[str, int]:
    """Read and_os/etc/var_retention.json (Rule #52 declarative config).

    Falls back to DEFAULT_RETENTION on any missing/invalid entry
    (zero silent exceptions for the pruner itself).
    """
    cfg: Dict[str, int] = dict(DEFAULT_RETENTION)
    vroot = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    cfg_path = os.path.join(vroot, "etc", "var_retention.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as handle:
            data = json.load(handle).get("checkpoints", {})
    except (OSError, ValueError, AttributeError, TypeError):
        data = {}
    for key in DEFAULT_RETENTION:
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            cfg[key] = value
    return cfg


def _dir_size(path: str) -> int:
    """Total size in bytes of a directory tree (0 when unreadable)."""
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    continue
    except OSError:
        pass
    return total


def prune_checkpoints(checkpoints_dir: str, keep_latest_n: Optional[int] = None,
                      keep_latest_version_anchors: Optional[int] = None) -> Dict[str, Any]:
    """Bound the checkpoints zone (Audit R5, decision R4, 2026-11-16).

    Keep set: (1) pre-release-* release anchors — always;
    (2) v<digit>-* version anchors — newest keep_latest_version_anchors
    by mtime; (3) working checkpoints — newest keep_latest_n.
    Explicit arguments override the declarative config
    and_os/etc/var_retention.json.

    Returns a summary dict: {"kept": [...], "removed": [...],
    "freed_bytes": int, "errors": [...]}.
    """
    limits = _load_retention_config()
    if keep_latest_n is None:
        keep_latest_n = limits["keep_latest_n"]
    if keep_latest_version_anchors is None:
        keep_latest_version_anchors = limits["keep_latest_version_anchors"]

    summary: Dict[str, Any] = {"kept": [], "removed": [], "freed_bytes": 0, "errors": []}
    try:
        entries = os.listdir(checkpoints_dir)
    except OSError as e:
        summary["errors"].append("listdir %s failed: %s" % (checkpoints_dir, e))
        return summary

    # (mtime, name) for directories only; checkpoints.json is a file and
    # is never touched.
    dirs = []
    for name in entries:
        path = os.path.join(checkpoints_dir, name)
        if not os.path.isdir(path):
            continue
        try:
            dirs.append((os.path.getmtime(path), name))
        except OSError as e:
            summary["errors"].append("stat %s failed: %s" % (name, e))
    dirs.sort(reverse=True)  # newest first

    release_anchors = [name for _mt, name in dirs if RELEASE_ANCHOR_RE.match(name)]
    version_anchors = [name for _mt, name in dirs
                       if not RELEASE_ANCHOR_RE.match(name) and VERSION_ANCHOR_RE.match(name)]
    working = [name for _mt, name in dirs
               if not RELEASE_ANCHOR_RE.match(name) and not VERSION_ANCHOR_RE.match(name)]
    keep = set(release_anchors)
    keep.update(version_anchors[:keep_latest_version_anchors])
    keep.update(working[:keep_latest_n])

    for _mt, name in dirs:
        if name in keep:
            summary["kept"].append(name)
            continue
        path = os.path.join(checkpoints_dir, name)
        try:
            size = _dir_size(path)
            shutil.rmtree(path)
            summary["removed"].append(name)
            summary["freed_bytes"] += size
        except OSError as e:
            summary["errors"].append("remove %s failed: %s" % (name, e))
    return summary


def prune_vault_shadow(shadow_dir: str, config_path: str,
                       now: Optional[float] = None) -> Dict[str, Any]:
    """Enforce the vault_shadow.json policy on a daily sweep.

    Cull order: age bound first (snapshots older than max_age_days are
    gone), then the per-target count bound on the survivors. The target
    key is the snapshot name minus its .snap_<timestamp> suffix.

    Returns a summary dict: {"kept": int, "removed": [...],
    "freed_bytes": int, "errors": [...]}.
    """
    summary: Dict[str, Any] = {"kept": 0, "removed": [], "freed_bytes": 0, "errors": []}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        max_age_days = float(cfg.get("max_age_days", 7))
        max_per_target = int(cfg.get("max_snapshots_per_target", 10))
    except (OSError, ValueError, json.JSONDecodeError) as e:
        summary["errors"].append("config %s unreadable: %s" % (config_path, e))
        return summary

    try:
        entries = os.listdir(shadow_dir)
    except OSError as e:
        summary["errors"].append("listdir %s failed: %s" % (shadow_dir, e))
        return summary

    if now is None:
        now = time.time()

    snapshots = []
    for name in entries:
        path = os.path.join(shadow_dir, name)
        if not os.path.isdir(path):
            continue
        try:
            snapshots.append({"name": name, "mtime": os.path.getmtime(path),
                              "path": path})
        except OSError as e:
            summary["errors"].append("stat %s failed: %s" % (name, e))

    # Age cull: only survivors enter the per-target count stage.
    survivors = [s for s in snapshots
                 if now - s["mtime"] <= max_age_days * 86400]

    # Per-target count cull: keep the newest max_per_target per target.
    by_target: Dict[str, List[Dict[str, Any]]] = {}
    for s in survivors:
        target = s["name"].rsplit(".snap_", 1)[0] if ".snap_" in s["name"] else s["name"]
        by_target.setdefault(target, []).append(s)
    keep = set()
    for items in by_target.values():
        items.sort(key=lambda s: s["mtime"], reverse=True)
        for s in items[:max_per_target]:
            keep.add(s["name"])

    for s in snapshots:
        if s["name"] in keep:
            summary["kept"] += 1
            continue
        try:
            size = _dir_size(s["path"])
            shutil.rmtree(s["path"])
            summary["removed"].append(s["name"])
            summary["freed_bytes"] += size
        except OSError as e:
            summary["errors"].append("remove %s failed: %s" % (s["name"], e))
    return summary
