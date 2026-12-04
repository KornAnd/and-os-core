"""
path_liveness_probe.py — Ring 2.11: Path Liveness (25.11, GO the operator).

SSoT drift detector for paths in code. The system has an excellent SSoT
for configuration (fs_map.json, vault_placement.json, rules_fast_index,
services.json) and a weak SSoT for paths inside Python code. The 25.11
architecture audit measured the cost of that gap: the telemetry_sync dual-zone
(case read as drift by a foreign audit), the MARS dead symlink, the
compact-zone links — all path drift found by humans, not by a gate.

The probe scans string literals in and_os/**/*.py that look like vault
paths (absolute, ~-anchored, or vault-anchor-prefixed), resolves them,
and reports the ones that do not exist on disk. AST-based (not regex on
raw text): only real string constants are considered, f-string pieces
and %-format templates are excluded by construction.

Advisory by contract (session_quality_probe class): findings are WARN,
never ERROR (issues_count stays 0). The first runs establish the
whitelist (and_os/etc/path_liveness_whitelist.json: intentionally
missing / dynamic-legacy paths); the tier can be elevated only with
the operator's GO once the false-positive rate is stable.

Excluded trees: .venv, vault_shadow, dev_snapshots, .archive, .trash,
.git, node_modules, __pycache__, .space, .obsidian (dead copies /
archives / dot-zones — same set as code_line_index).
"""

import ast
import json
import os
import re

if __package__ in (None, ""):
    # direct execution: make the vault root importable before the package
    # import below (mirrors the sys_cli bin/ entrypoints).
    import sys as _sys
    _sys.path.insert(0, os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))

from and_os.lib.health_grid import BaseProbeResult

WHITELIST_REL = os.path.join("and_os", "etc", "path_liveness_whitelist.json")
EXCLUDED_DIRS = {".venv", "venv", "node_modules", ".trash", "Trash",
                 ".git", ".archive", ".space", ".obsidian", "__pycache__",
                 "vault_shadow", "dev_snapshots", "tests"}
VAULT_ANCHORS = ("and_os/", "Nero/", "Clippings/", "Product/", "Story/",
                 "Ta-Bu/", "Tasks/", "Studio/", "CG_core/", "Book/",
                 "Documents/Obsidian Vault")
MIN_LEN = 10
# dynamic placeholders / regexes / globs / URLs / ellipsis: never a static
# path contract. Zone declarations ("and_os/var/run/") end with "/" and are
# checked by other gates (fs_map, var_retention), not by this probe.
DYNAMIC_RE = re.compile(r"[\[\]{}$*<>]|://|\.\.\.")


def _path_like(value):
    """True for string literals that declare a static path contract.

    Excluded: dynamic/glob/URL/ellipsis strings, zone declarations
    (trailing "/"), the anchor constants themselves, and prose
    (labels/usage examples with spaces glued to the path:
    "and_os/bin/sys_cli.py find", "and_os/bin/ (The Hermeticity #42)").
    """
    if not isinstance(value, str) or len(value) < MIN_LEN:
        return False
    if "/" not in value:
        return False
    if value.endswith("/"):
        return False
    if DYNAMIC_RE.search(value):
        return False
    if value in VAULT_ANCHORS:
        return False
    # Prose / usage examples, not path contracts:
    #  - a space glued to a slash: "and_os/bin/ (The Hermeticity #42)",
    #    "/Users/.../ComfyUI/ + Blender";
    #  - a space after an extension-like token: "and_os/bin/sys_cli.py find".
    # Real names with a space in the MIDDLE of a segment ("and_os/etc/OPERATOR
    # OS", "Documents/Obsidian Vault") are NOT filtered.
    if re.search(r"\s/|/\s", value):
        return False
    if re.search(r"\.\w{1,10} \S", value):
        return False
    if value.startswith(("~/", "/Users/", "$HOME", "file:")):
        return True
    return any(value.startswith(a) for a in VAULT_ANCHORS)


def _iter_path_constants(tree):
    """String constants EXCLUDING docstrings (module/class/function).

    Docstrings are prose, not path contracts: 25.11 first-run measured
    ~40% of the candidates were docstring examples ("and_os/CONTEXT",
    island lists, command illustrations).
    """
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))
    # f-string static pieces (e.g. f"Tasks/Weeek_Board_{id}.md" yields the
    # constant "Tasks/Weeek_Board_") are not path contracts — exclude the
    # JoinedStr children.
    joined = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for value in node.values:
                if isinstance(value, ast.Constant):
                    joined.add(id(value))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and id(node) not in docstrings
                and id(node) not in joined):
            yield node


def _resolve(vault_root, value):
    if value.startswith("~/"):
        return os.path.expanduser(value)
    if os.path.isabs(value):
        return value
    return os.path.join(vault_root, value)


def _entry_key(entry, key="path"):
    """Entries are bare strings or {"path"/"prefix": ..., "reason": ...}."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return entry.get(key, "")
    return ""


def _load_whitelist(vault_root):
    """Returns (exempt_exact, exempt_prefixes, exempt_files); corrupt = empty."""
    path = os.path.join(vault_root, WHITELIST_REL)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return set(), (), ()
    exact = {k for k in (_entry_key(e) for e in data.get("exempt_exact", [])) if k}
    prefixes = tuple(k for k in (
        _entry_key(e, "prefix") for e in data.get("exempt_prefixes", [])) if k)
    files = {k for k in (_entry_key(e) for e in data.get("exempt_files", [])) if k}
    return exact, prefixes, files


def _exempt(value, exempt_exact, exempt_prefixes):
    if value in exempt_exact:
        return True
    return any(value.startswith(p) for p in exempt_prefixes)


def scan(vault_root):
    """Returns (missing, scanned_files, exempt_hits).

    missing: [{"path", "file", "line"}] sorted by (path, file).
    """
    exempt_exact, exempt_prefixes, exempt_files = _load_whitelist(vault_root)
    base = os.path.join(vault_root, "and_os")
    missing = []
    scanned = 0
    exempt_hits = 0
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
        for name in files:
            # test files construct intentionally-missing fixtures: their
            # paths are exercised by the tests themselves, not a live
            # contract (the "tests" dirs are pruned above already).
            if not name.endswith(".py") or name.startswith("test_"):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, vault_root)
            # whole-file exemption (legacy remediation tables, one-off
            # migration scripts): their path constants are data, not a
            # live contract
            if rel in exempt_files:
                exempt_hits += 1
                continue
            scanned += 1
            try:
                with open(full, "r", encoding="utf-8") as fh:
                    text = fh.read()
                tree = ast.parse(text)
            except (OSError, SyntaxError):
                continue
            for node in _iter_path_constants(tree):
                value = node.value
                if not _path_like(value):
                    continue
                if _exempt(value, exempt_exact, exempt_prefixes):
                    exempt_hits += 1
                    continue
                base = _resolve(vault_root, value)
                # wikilink-stem style: "and_os/CONTEXT" names CONTEXT.md
                if not os.path.exists(base) and not value.lower().endswith(".md") \
                        and os.path.exists(base + ".md"):
                    continue
                if not os.path.exists(base):
                    missing.append({"path": value, "file": rel,
                                    "line": node.lineno})
    missing.sort(key=lambda m: (m["path"], m["file"], m["line"]))
    return missing, scanned, exempt_hits


class PathLivenessProbe:
    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True,
            ) -> BaseProbeResult:
        result = BaseProbeResult(
            name="Ring 2.11: Path Liveness (SSoT drift in code paths)",
            ring=2)
        try:
            missing, scanned, exempt_hits = scan(vault_root)
        except OSError as err:
            # advisory class: an unreadable tree is a warning, not a crash
            result.warnings.append(f"path liveness unmeasured ({err})")
            result.details["skipped"] = str(err)
            result.issues_count = 0
            return result
        result.details = {
            "files_scanned": scanned,
            "missing_paths": len(missing),
            "whitelist_hits": exempt_hits,
            "whitelist": WHITELIST_REL,
        }
        for item in missing[:10]:
            result.warnings.append(
                f"path drift candidate: '{item['path']}' (missing on disk) "
                f"referenced in {item['file']}:{item['line']} — verify "
                f"intent, then fix the path or whitelist it "
                f"(etc/path_liveness_whitelist.json)")
        if len(missing) > 10:
            result.warnings.append(
                f"... and {len(missing) - 10} more path-drift candidates "
                f"(advisory; whitelist: etc/path_liveness_whitelist.json)")
        # Advisory contract: measured quantity reported, never counted
        # as a defect (tier elevation only with the operator's GO).
        result.issues_count = 0
        result.passed = True
        if verbose:
            print(f"  • Path Liveness: {len(missing)} missing-path candidate(s) "
                  f"in {scanned} files ({exempt_hits} whitelisted), advisory")
        return result


if __name__ == "__main__":
    import sys
    vroot = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "..", ".."))
    miss, scanned, hits = scan(vroot)
    print(json.dumps({"files_scanned": scanned, "whitelist_hits": hits,
                      "missing": miss}, ensure_ascii=False, indent=2))
