#!/usr/bin/env python3
"""
vfs.py — Virtual File System & Path Resolver for AnD os.
Part of AnD os Kernel Core (and_os/lib/core/).

Provides hermetic path resolution, directory standards, and safe root discovery.
Principles: Idempotency (Rule №42), Hermetic Paths (Rule №40/42).
"""

import os
from pathlib import Path

def get_vault_root() -> str:
    """VFS-2 (13.12 kernel audit, Rule #55 SSoT): delegate to root_config —
    the canonical resolver (marker-validated, AND_VAULT_ROOT/AND_ROOT env
    override honored, fail-closed RootResolutionError).

    Pre-fix this module carried its OWN upward search (SYSTEM.md AND
    system.json AND-logic) plus a SILENT wrong-root fallback (three levels
    up): a directory could be a valid vault per root_config and invalid
    here, and the explicit env override was ignored entirely. One source,
    one contract."""
    from and_os.lib.core.root_config import resolve_vault_root
    return resolve_vault_root()

VAULT_ROOT = get_vault_root()
AND_OS_ROOT = os.path.join(VAULT_ROOT, "and_os")

# Standard POSIX / FHS System Directories
DIR_BIN = os.path.join(AND_OS_ROOT, "bin")
DIR_BOOT = os.path.join(AND_OS_ROOT, "boot")
DIR_ETC = os.path.join(AND_OS_ROOT, "etc")
DIR_LIB = os.path.join(AND_OS_ROOT, "lib")
DIR_OPT = os.path.join(AND_OS_ROOT, "opt")
DIR_PROC = os.path.join(AND_OS_ROOT, "proc")
DIR_SBIN = os.path.join(AND_OS_ROOT, "sbin")
DIR_SRV = os.path.join(AND_OS_ROOT, "srv")
DIR_VAR = os.path.join(AND_OS_ROOT, "var")

# Subdirectories
DIR_DB = os.path.join(DIR_VAR, "db")
DIR_LOG = os.path.join(DIR_VAR, "log")
DIR_RUN = os.path.join(DIR_VAR, "run")

class VaultPathError(ValueError):
    """K-H3 (13.12 kernel audit): resolve_path containment violation."""
    pass


def resolve_path(relative_or_absolute: str) -> str:
    """Safely resolves a path relative to VAULT_ROOT — CONTAINED to the vault.

    K-H3 (13.12 kernel audit): the pre-fix version returned absolute inputs
    as-is and let `..`-laden relative inputs escape the vault — a traversal
    primitive despite the "hermetic path resolution" header. Both forms are
    now contained: the resolved path (realpath, symlink-safe) must lie under
    VAULT_ROOT, else VaultPathError. No internal callers existed pre-fix
    (only the lib.core re-export), so the contract tightening is safe;
    out-of-vault resolution belongs to root_config.resolve_pulsar_root, not
    to the vault resolver.
    """
    candidate = (os.path.abspath(relative_or_absolute)
                 if os.path.isabs(relative_or_absolute)
                 else os.path.abspath(os.path.join(VAULT_ROOT, relative_or_absolute)))
    vault_real = os.path.realpath(VAULT_ROOT)
    real = os.path.realpath(candidate)
    if real != vault_real and not real.startswith(vault_real + os.sep):
        raise VaultPathError(
            f"resolve_path: {relative_or_absolute!r} resolves outside the "
            f"vault root ({vault_real}) — containment violation (K-H3)")
    return candidate

def ensure_system_dirs():
    """Ensures all standard runtime and data directories exist."""
    for p in [DIR_VAR, DIR_DB, DIR_LOG, DIR_RUN, DIR_PROC]:
        os.makedirs(p, exist_ok=True)
