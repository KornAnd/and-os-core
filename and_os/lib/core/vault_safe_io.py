"""
vault_safe_io.py — Centralized Safe I/O Gateway for Obsidian Vault Notes (AnD os v1.10.0)
Complies with Vault Access Invariant (Rule #19) and Clean Code protocol (ub-mode).
Provides atomic writes, YAML frontmatter validation, literal link-corruption-marker
detection (NOT AST parsing — see validate_note_content),
and payload ceiling checks.
"""

import os
import re
import sys
from pathlib import Path
from typing import Optional, Tuple

MAX_NOTE_PAYLOAD_BYTES = 50 * 1024 * 1024  # 50 MB safety ceiling
CORRUPTION_MARKERS = [chr(91) + chr(91) + chr(124) + chr(93) + chr(93)]  # [[|]]


class VaultSafeIOError(Exception):
    """Base exception for Vault Safe I/O violations."""
    pass


def _assert_vault_containment(p: "Path") -> None:
    """K-H2 (13.12 kernel audit): vault_safe_io is the Rule #19 gateway for
    VAULT NOTES — every write must stay under the vault root. The pre-fix
    version had NO containment: any caller holding a user/LLM-controlled
    path got an arbitrary file-overwrite primitive, and `Path.resolve()`
    before the write turned a symlink inside the vault into a
    symlink-traversal WRITE. Mirrors mcp_vault_guard._safe_resolve
    (realpath both sides). Lazy import of the canonical resolver keeps the
    kernel layering acyclic.
    """
    from and_os.lib.core.root_config import resolve_vault_root
    vault_real = os.path.realpath(resolve_vault_root())
    target_real = os.path.realpath(str(p))
    if target_real != vault_real and not target_real.startswith(vault_real + os.sep):
        raise VaultSafeIOError(
            f"Vault containment violation (Rule #19): {p} resolves outside "
            f"the vault root ({vault_real}) — vault_safe_write accepts VAULT "
            f"NOTES only; an out-of-vault write is a traversal/exfil surface")


def check_frontmatter(content: str) -> Tuple[bool, Optional[str]]:
    """Strict frontmatter fence contract (f6b, 26.11 — SSoT, Rule #55).

    The strictest variant of the 22.11 fence audit, moved here from
    mcp_vault_guard so every validator shares one contract:
      - notes without frontmatter pass;
      - an opening '---' without a closing fence is rejected;
      - a closing fence glued to the first body line (`---# Title`)
        is rejected — it silently voids the frontmatter in Obsidian
        (4 notes found in the vault, 22.11);
      - tab indentation inside the YAML block is rejected (YAML
        forbids tabs).
    """
    if not content.startswith("---"):
        return True, None
    parts = content.split("---", 2)
    if len(parts) < 3:
        return False, "Malformed YAML frontmatter: missing closing '---' fence."
    if parts[2] and not parts[2].startswith(("\n", "\r")):
        return False, "Malformed YAML frontmatter: closing fence is not on its own line."
    if "\t" in parts[1]:
        return False, "YAML frontmatter error: tabs are forbidden in YAML indentation."
    return True, None


def validate_note_content(content: str) -> Tuple[bool, Optional[str]]:
    """
    Validates note content: payload byte ceiling, literal link-corruption
    marker scan, and YAML frontmatter fence integrity.

    VSI-3 HONESTY (13.12 kernel audit): there is NO AST parsing here. The
    "link corruption prevention" is a literal marker scan (CORRUPTION_MARKERS)
    plus frontmatter fence checks — it cannot detect malformed wikilinks in
    general. Pre-fix docstrings claimed "AST syntax" validation; that was an
    over-claim (the real AST gate lives in the MCP vault-guard layer).
    Returns (True, None) if clean, or (False, error_message).
    """
    if len(content.encode("utf-8")) > MAX_NOTE_PAYLOAD_BYTES:
        # f7 (26.11, A2b): the message must report BYTES - the old text
        # printed len(content) (chars) with a "bytes" label.
        return False, (f"Payload ceiling exceeded: "
                       f"{len(content.encode('utf-8'))} bytes")

    for marker in CORRUPTION_MARKERS:
        if marker in content:
            return False, f"Detected link corruption marker: {repr(marker)}"

    # f6b (26.11): the fence contract lives in check_frontmatter (SSoT) —
    # previously only the unclosed case was checked here while the MCP
    # path carried the stricter glued-fence/tab checks.
    return check_frontmatter(content)


def vault_safe_write(
    target_path: str,
    content: str,
    validate: bool = True,
    create_parents: bool = True
) -> bool:
    """
    Safely writes markdown content to the target file with atomic temp-swap.
    
    Args:
        target_path: Absolute or relative file path to note.
        content: String content to write.
        validate: If True, runs the ceiling/marker/frontmatter checks before
            writing (VSI-3: literal checks, no AST parsing).
        create_parents: If True, automatically creates missing parent directories.
    
    Returns:
        bool: True on success.
    
    Raises:
        VaultSafeIOError: On validation failure or atomic write failure.
    """
    if validate:
        is_valid, err = validate_note_content(content)
        if not is_valid:
            raise VaultSafeIOError(f"Validation failed for {target_path}: {err}")

    p = Path(target_path).resolve()
    _assert_vault_containment(p)  # K-H2: Rule #19 containment (symlink-safe)
    if create_parents:
        p.parent.mkdir(parents=True, exist_ok=True)

    temp_path = p.parent / f".tmp_{p.name}_{os.getpid()}"
    try:
        with open(temp_path, "w", encoding="utf-8") as tf:
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())

        os.replace(temp_path, p)
        return True
    except OSError as e:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise VaultSafeIOError(f"Atomic file write failed for {target_path}: {e}") from e
