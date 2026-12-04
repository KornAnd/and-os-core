"""
pycache_quarantine.py — Single quarantine + prune surface for stray
__pycache__ trees (Rule #71 / R-5). Part of AnD os VFS Subsystem.

Why a quarantine zone instead of the home trash (03.12 W-FIX2, the operator
GO): quarantined bytecode is a REGENERABLE build artifact (the Rule #71
purity gate treats it as pollution, not data), and the home trash has
an advisory 200 MB cap with NO auto-delete (Rule #53). Every suite run
of the EP02 canary (Blender embedded python, S-19: no env guard works)
leaks pycache into the Vault, so quarantine-to-trash would grow it
without bound. A dedicated, REGISTERED cache zone (Rule #72 channel
`pycache_quarantine`) with a writer-side cap + oldest-eviction is the
bounded home for this class - the same treatment as any other
regenerable cache.

Both functions take their target paths as parameters (unit-testable),
are safe on missing paths, and never raise: failures are reported in
the returned summary dict (zero silent exceptions, house standard).
"""

import os
import shutil
import sys
import time

#: Canonical quarantine zone (system home, outside the Vault - Rule #71).
DEFAULT_ZONE = os.path.expanduser(
    os.path.join("~", ".and_os", "var", "cache", "pycache_quarantine"))

#: Cap for the quarantine zone; the oldest entries are evicted until
#: the total size drops under it (regenerable bytecode, not data).
DEFAULT_CAP_BYTES = 50 * 1024 * 1024  # 50 MB


def _dir_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                # a file that vanished mid-walk has no size to add -
                # skip the entry (zero-silent-except: no bare pass)
                continue
    return total


def quarantine_pycache_dirs(items, zone: str = DEFAULT_ZONE,
                            cap_bytes: int = DEFAULT_CAP_BYTES) -> dict:
    """Move each __pycache__ directory into the quarantine zone.

    ``items`` is an iterable of ``(src_path, display_name)`` pairs: the
    full source path to move and the name used for the zone entry
    (typically the vault-/app-relative path). Zone naming follows the
    historical convention ``pycache__{name with separators as __}__{epoch}``
    so a re-quarantine of the same path in the same second still lands
    on a unique destination. Returns a summary dict:
    ``{"quarantined": [name, ...], "failed": [{"path": ..., "error": ...}]}``.
    A path that no longer exists (a concurrent sweeper beat us to it)
    is skipped: it is recorded nowhere and fails nothing.
    """
    os.makedirs(zone, exist_ok=True)
    stamp = int(time.time())
    quarantined = []
    failed = []
    for src, name in items:
        if not os.path.isdir(src):
            continue  # already gone (a concurrent sweeper beat us to it)
        safe = str(name).replace(os.sep, "__").lstrip("__")
        dst = os.path.join(zone, f"pycache__{safe}__{stamp}")
        if os.path.exists(dst):
            dst = os.path.join(
                zone, f"pycache__{safe}__{stamp}_{os.getpid()}")
        try:
            shutil.move(src, dst)
        except OSError as exc:
            # Zero-silent-except: a quarantine that cannot complete is
            # reported to the caller (the gate decides RED/PASS).
            failed.append({"path": str(name), "error": str(exc)})
            continue
        quarantined.append(str(name))
    prune_zone(zone, cap_bytes)
    return {"quarantined": quarantined, "failed": failed}


def prune_zone(zone: str = DEFAULT_ZONE,
               cap_bytes: int = DEFAULT_CAP_BYTES) -> dict:
    """Evict the OLDEST quarantined entries until the zone is under the
    cap. The entries are quarantined bytecode (regenerable, Rule #71
    class) - eviction is the declared enforcement of the channel, not a
    data deletion (Rule #53). Returns
    ``{"evicted": [name, ...], "evicted_bytes": int}``.
    """
    if not os.path.isdir(zone):
        return {"evicted": [], "evicted_bytes": 0}
    entries = []
    for name in os.listdir(zone):
        full = os.path.join(zone, name)
        if not os.path.isdir(full):
            continue
        try:
            entries.append((os.path.getmtime(full), full, name))
        except OSError:
            continue  # vanished mid-listing
    entries.sort()  # oldest first
    evicted = []
    evicted_bytes = 0
    for _mtime, full, name in entries:
        if _dir_size(zone) < cap_bytes:
            break
        try:
            size = _dir_size(full)
            shutil.rmtree(full)
        except OSError as exc:
            sys.stderr.write(
                f"[pycache_quarantine] Notice: prune failed for {name} "
                f"({exc})\n")
            continue
        evicted.append(name)
        evicted_bytes += size
    return {"evicted": evicted, "evicted_bytes": evicted_bytes}
