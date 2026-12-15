#!/usr/bin/env python3
"""
quick_verify.py - Fast Pre-Flight Verification Loop for AnD os.
Inspired by Everything-Claude-Code verification principles and adapted for macOS, Python & Swift.

Phases:
  Phase 1: Syntax & Build Check (AST compile for Python, swiftc parse for Swift)
  Phase 2: Types & Semantic Linting (Type annotations, undefined names, ruff/pyright if present)
  Phase 3: Clean Code & Band-Aid Guard (Detect bare excepts, pass-only handlers, deep nesting)
  Phase 4: Unit Regression (Runs focused test suite for targeted modules if tests exist)
  Phase 5: Secret & Security Scan (Detect sk-, ghp-, AKIA, hardcoded tokens)
  Phase 6: Diff Hygiene & Size Analysis (Git diff line count check and status report)
  Phase 7: Closed-Loop Memory & Knowledge Integrity Guard
  Phase 8: Rules Fast Index Freshness Gate (SYSTEM.md parity check)
  Phase 9: Canonical Port Map Gate (C16: allocation, services.json parity,
           supervised liveness)
  Phase 10: Bytecode Hygiene Sweep (R-5, 20.11: no __pycache__ outside the
           allowed zones — pycache must never accumulate in the sovereign
           vault; 03.12 W-P10QUAR owner GO: self-healing QUARANTINE — every
           found __pycache__ is moved to the canonical home trash (Rule #53),
           the phase passes with a visible quarantine count and fails only
           when a quarantine move itself fails)
"""

import os
import sys
import ast
import re
import json
import time
import shutil
import socket
import argparse
import subprocess
from pathlib import Path
from typing import List, Dict, Any, Optional

sys.dont_write_bytecode = True

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.getenv("AND_VAULT_ROOT") or os.getenv("AND_ROOT") or os.path.abspath(os.path.join(SCRIPT_DIR, "../.."))
if VAULT_ROOT not in sys.path:
    sys.path.insert(0, VAULT_ROOT)

IGNORE_DIRS = {".space", ".obsidian", ".trash", "Trash", ".opencode", ".makemd", ".smart-env", ".git", "node_modules", ".archive", "var", "vault_shadow", "__pycache__", ".venv", ".build"}

# Patterns for secret scan (strictly alphanumeric keys).
# Ranges follow the SSoT: and_os/lib/skills/system-audit/scripts/
# security_scan.py SECRET_PATTERNS (D1, 17.11: one open range per family,
# a superset of the legacy {24,64}/{20,40} ranges — a 22-char token must
# trip every gate identically).
SECRET_PATTERNS = [
    re.compile(r"sk-[a-zA-Z0-9]{20,}"),
    re.compile(r"ghp_[a-zA-Z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"password\s*=\s*['\"][^'\"]{8,}['\"]", re.IGNORECASE)
]

# Self-canary marker (SSoT: and_os/lib/skills/system-audit/scripts/
# security_scan.py CANARY_MARKER_RE; F3 07.12 parity). A secret-looking
# literal marked this way (matched line or +/-1) is a test fixture: the
# deep scan still detects and tags it, but this gate must not fail on it
# (D1 17.11 - a token trips every gate IDENTICALLY, fixtures included).
CANARY_MARKER_RE = re.compile(r"(?i)self-test canary|canary-fixture")

# Canonical Vault Root Directories (Rule #4, #7, #27)
# Creating any directory in Vault root outside this set is strictly forbidden.
# F5: .git is whitelisted because the published open-source package is a git
# checkout - the VCS metadata directory at the root of a fresh clone is
# legitimate and must not fail the flagship pre-flight gate (Rules #4/#7
# govern the hermetic Obsidian Vault, where the air-gap invariant forbids git).
CANONICAL_ROOT_DIRECTORIES = frozenset({
    ".archive", ".git", ".makemd", ".obsidian", ".opencode", ".smart-env", ".space", ".trash", "Trash",
    "Book", "CG_core", "Clippings", "Industry", "Nero", "Product", "Story", "Ta-Bu", "Tags", "Tasks", "Studio",
    "and_os", "docs"
})




def check_port_map(port_map_path: str, services_json_path: str) -> tuple:
    """C16: validate the canonical local port registry (pure, testable).

    Returns (ok, errors, entries_checked). Checks:
      1. no double allocation of a local port (1024-65535);
      2. parity with services.json: a supervised=true entry must exist
         there, and every ported services.json service must be in the map
         (name mismatch is an error);
      3. supervised local services must be listening on 127.0.0.1.
    Fails closed on a missing/corrupt registry.
    """
    errors: List[str] = []
    try:
        with open(port_map_path, "r", encoding="utf-8") as f:
            entries = json.load(f).get("ports", [])
    except (OSError, json.JSONDecodeError, AttributeError) as err:
        return False, [f"port_map.json unreadable: {err.__class__.__name__}: {err}"], 0

    seen: Dict[int, str] = {}
    for entry in entries:
        try:
            port = int(entry["port"])
        except (KeyError, ValueError, TypeError):
            errors.append(f"malformed port entry: {entry!r}")
            continue
        svc = entry.get("service", "?")
        if not 1024 <= port <= 65535:
            errors.append(f"{svc}: port {port} outside 1024-65535")
        if port in seen:
            errors.append(f"port {port} double-allocated: {seen[port]} and {svc}")
        else:
            seen[port] = svc

    # Parity with services.json (the SSoT for supervised services)
    svc_ports: Dict[int, str] = {}
    on_demand_ids: set = set()
    try:
        with open(services_json_path, "r", encoding="utf-8") as f:
            for s in json.load(f).get("services", []):
                # 23.11 A1: multi-port services expose a `ports` list
                # (one process, several contours); every port in the list
                # participates in the parity, not only the primary.
                ports_list = s.get("ports")
                if isinstance(ports_list, list) and ports_list:
                    for p in ports_list:
                        try:
                            svc_ports[int(p)] = s.get("id", "?")
                        except (TypeError, ValueError):
                            continue
                elif s.get("port"):
                    svc_ports[int(s["port"])] = s.get("id", "?")
                # 27.11 (the operator GO): an on-demand resident may be idle —
                # collected for the liveness exemption below.
                if not s.get("autostart", True):
                    on_demand_ids.add(s.get("id"))
        for port, sid in svc_ports.items():
            if port not in seen:
                errors.append(
                    f"services.json service '{sid}' (port {port}) is missing from port_map.json"
                )
            elif seen[port] != sid:
                errors.append(
                    f"port {port} mismatch: services.json '{sid}' vs port_map '{seen[port]}'"
                )
        for port, svc in seen.items():
            entry = next((e for e in entries if e.get("port") == port), None)
            if entry and entry.get("supervised") and port not in svc_ports:
                errors.append(
                    f"port_map marks '{svc}' (port {port}) supervised but services.json has no such service"
                )
    except (OSError, json.JSONDecodeError) as err:
        errors.append(f"services.json unreadable (parity check skipped): {err}")

    # Liveness: supervised local services must be listening
    for entry in entries:
        try:
            port = int(entry["port"])
        except (KeyError, ValueError, TypeError):
            continue
        if entry.get("supervised"):
            # 27.11 (the operator GO): an on-demand resident (autostart false in
            # services.json) is legitimately idle between launches — the
            # liveness requirement applies to always-on services only
            # (the supervisor's probe is the liveness authority once an
            # on-demand service is started).
            if entry.get("service") in on_demand_ids:
                continue
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                    pass
            except OSError:
                errors.append(
                    f"supervised service '{entry.get('service', '?')}' (port {port}) is not listening on 127.0.0.1"
                )

    return len(errors) == 0, errors, len(entries)


class QuickVerifier:
    def __init__(self, root_dir: str, target_paths: Optional[List[str]] = None,
                 verbose: bool = False, quarantine_root: Optional[str] = None):
        # Path (not str): the Phase 10 contract and the test suite use
        # `verifier.root_dir / "..."` path-joining (R-5, 20.11).
        self.root_dir = Path(os.path.abspath(root_dir))
        self.target_paths = target_paths or []
        self.verbose = verbose
        # Phase 10 quarantine destination: the registered capped cache
        # zone (Rule #72 channel `pycache_quarantine`; 03.12 W-FIX2:
        # quarantined bytecode is regenerable, not data - the home
        # trash's no-auto-delete Rule #53 semantics do not fit it and
        # the per-suite-run canary inflow would grow the trash without
        # bound). Injectable for hermetic tests so the unit suite never
        # touches the real zone (Path, for the R-5 contract's
        # path-joining; None -> the module default zone).
        self.quarantine_root = (
            Path(quarantine_root) if quarantine_root else None)
        self.results = {
            "phase0_toolchain": {"passed": True, "errors": [], "details": {}},
            "phase1_syntax": {"passed": True, "errors": []},
            "phase2_types": {"passed": True, "errors": [], "warnings": []},
            "phase3_clean_code": {"passed": True, "errors": [], "warnings": []},
            "phase4_tests": {"passed": True, "errors": [], "tests_run": 0},
            "phase5_security": {"passed": True, "errors": []},
            "phase6_diff": {"passed": True, "files_changed": 0, "lines_added": 0, "lines_removed": 0},
            "phase7_memory": {"passed": True, "errors": [], "items_count": 0},
            # M-M2 (audit 13.14): phase8 was ABSENT from both the init
            # and the verdict AND-chain — the "fail-closed" release-
            # ledger gate exited 0 on red (a dead gate). Initialized
            # here so an exception inside the phase body yields a RED
            # verdict instead of a KeyError crash.
            "phase8_rules": {"passed": True, "errors": []},
            "phase9_port_map": {"passed": True, "errors": [], "ports_checked": 0},
            "phase10_pycache": {"passed": True, "errors": [], "pycache_dirs": 0,
                                "quarantined": 0, "quarantined_paths": []},
            "phase11_doc_index": {"passed": True, "errors": [],
                                  "skipped": False},
            "phase12_code_index": {"passed": True, "errors": []},
            "phase13_metadata": {"passed": True, "errors": []}
        }

    def _walk_code_files(self, dir_path: str, extensions: tuple) -> List[str]:
        """Recursively collects files with the given extensions under dir_path."""
        resolved = []
        for root, _, files in os.walk(dir_path):
            for name in files:
                if name.endswith(extensions):
                    resolved.append(os.path.join(root, name))
        return resolved

    def get_staged_or_modified_files(self) -> List[str]:
        if self.target_paths:
            resolved = []
            for p in self.target_paths:
                full = os.path.abspath(p) if os.path.isabs(p) else os.path.abspath(os.path.join(self.root_dir, p))
                if os.path.exists(full):
                    if os.path.isdir(full):
                        resolved.extend(self._walk_code_files(full, (".py", ".swift", ".json", ".md")))
                    else:
                        resolved.append(full)
            return resolved

        try:
            cmd = ["git", "status", "--porcelain"]
            p = subprocess.run(cmd, cwd=self.root_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if p.returncode == 0:
                files = []
                for line in p.stdout.splitlines():
                    if len(line) > 3:
                        path_part = line[3:].strip()
                        if " -> " in path_part:
                            path_part = path_part.split(" -> ")[1].strip()
                        full = os.path.join(self.root_dir, path_part)
                        if os.path.exists(full) and not os.path.isdir(full):
                            files.append(full)
                if files:
                    return files
        except (OSError, subprocess.SubprocessError) as err:
            # Sovereign vault is git-less by policy (Rule #67): the mtime
            # fallback below becomes the source of truth.
            sys.stderr.write(
                f"[quick_verify] Notice: git status unavailable ({err.__class__.__name__}); using mtime scan\n"
            )

        # Fallback to scanning recently modified files in and_os
        candidates = []
        skipped = []
        now = time.time()
        for sub in ["and_os/bin", "and_os/lib", "and_os/tests", "Nero/xcode"]:
            full_sub = os.path.join(self.root_dir, sub)
            if os.path.exists(full_sub):
                for fp in self._walk_code_files(full_sub, (".py", ".swift")):
                    try:
                        mtime = os.path.getmtime(fp)
                    except OSError:
                        skipped.append(fp)
                        continue
                    if now - mtime < 3600 * 24:
                        candidates.append(fp)
        if skipped:
            sys.stderr.write(
                f"[quick_verify] Notice: {len(skipped)} file(s) unreadable during mtime scan, skipped\n"
            )
        return candidates

    def run_phase0_toolchain(self) -> None:
        """Phase 0: Toolchain & Environment Parity Gate (Rule #68)."""
        try:
            from and_os.lib.core.toolchain import ToolchainManager
            tm = ToolchainManager(os.path.abspath(self.root_dir))
            res = tm.check_parity()
            self.results["phase0_toolchain"]["passed"] = res["passed"]
            self.results["phase0_toolchain"]["errors"] = res["errors"]
            self.results["phase0_toolchain"]["details"] = res["stack"]
        except Exception as e:
            self.results["phase0_toolchain"]["passed"] = False
            self.results["phase0_toolchain"]["errors"].append(f"Toolchain check failed: {e}")

    def run_phase1_syntax(self, files: List[str]) -> None:
        """Phase 1: Syntax & Build Check."""
        for f in files:
            if f.endswith(".py"):
                try:
                    with open(f, "r", encoding="utf-8") as fh:
                        content = fh.read()
                    ast.parse(content, filename=f)
                except SyntaxError as e:
                    self.results["phase1_syntax"]["passed"] = False
                    self.results["phase1_syntax"]["errors"].append(f"{f}:{e.lineno}: SyntaxError: {e.msg}")
                except Exception as e:
                    self.results["phase1_syntax"]["passed"] = False
                    self.results["phase1_syntax"]["errors"].append(f"{f}: ReadError: {e}")
            elif f.endswith(".swift"):
                # Fast swiftc syntax parse
                try:
                    cmd = ["swiftc", "-parse", f]
                    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    if p.returncode != 0:
                        self.results["phase1_syntax"]["passed"] = False
                        err_line = p.stderr.splitlines()[0] if p.stderr else "Swift parse failed"
                        self.results["phase1_syntax"]["errors"].append(f"{f}: {err_line}")
                except FileNotFoundError:
                    pass

    def run_phase2_types(self, files: List[str]) -> None:
        """Phase 2: Types & Semantic Linting."""
        # Check python type annotations presence on functions if in core
        for f in files:
            if f.endswith(".py") and "and_os" in f:
                try:
                    with open(f, "r", encoding="utf-8") as fh:
                        tree = ast.parse(fh.read(), filename=f)
                    for node in ast.walk(tree):
                        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                            # Check if public function has return annotation
                            if node.returns is None and "test" not in f and "scratch" not in f:
                                rel = os.path.relpath(f, self.root_dir)
                                self.results["phase2_types"]["warnings"].append(
                                    f"{rel}:{node.lineno}: Function '{node.name}' lacks return type annotation"
                                )
                except (SyntaxError, ValueError, OSError, RecursionError) as err:
                    self.results["phase2_types"]["warnings"].append(
                        f"{os.path.relpath(f, self.root_dir)}: AST annotation scan skipped: {err.__class__.__name__}: {err}"
                    )

    def run_phase3_clean_code(self, files: List[str]) -> None:
        """Phase 3: Clean Code & Band-Aid Guard (Rule #19 & DEV_PROTOCOL) + Vault Root Hygiene Guard (Rule #4, #7)."""
        # 1. Vault Root Directory Whitelist Guard (<0.001s)
        try:
            for entry in os.listdir(self.root_dir):
                full_p = os.path.join(self.root_dir, entry)
                if os.path.isdir(full_p):
                    if entry not in CANONICAL_ROOT_DIRECTORIES:
                        self.results["phase3_clean_code"]["passed"] = False
                        self.results["phase3_clean_code"]["errors"].append(
                            f"Vault Root Hygiene Violation: Unauthorized directory '{entry}/' found in Vault root. "
                            f"Rule #4 & #7 forbid creating folders in root. Tests belong strictly in 'and_os/tests/' "
                            f"or 'and_os/opt/apps/<app>/tests/'."
                        )
        except Exception as e:
            self.results["phase3_clean_code"]["warnings"].append(f"Root whitelist scan error: {e}")

        # 2. WebDAV / File naming hygiene guard (<0.005s)
        try:
            from and_os.lib.vault.hygiene import validate_name
            for f in files:
                basename = os.path.basename(f)
                ok, errs = validate_name(basename)
                if not ok:
                    rel = os.path.relpath(f, self.root_dir)
                    self.results["phase3_clean_code"]["passed"] = False
                    self.results["phase3_clean_code"]["errors"].append(
                        f"{rel}: WebDAV naming violation: {', '.join(errs)}"
                    )
        except (OSError, ValueError) as err:
            self.results["phase3_clean_code"]["warnings"].append(
                f"WebDAV naming scan partially failed: {err.__class__.__name__}: {err}"
            )

        # 3. Hardware Token Barrier (Rule #16 & Rule #24 Invariant)
        for f in files:
            norm_f = f.replace("\\", "/")
            if ("/analytic_" in norm_f and "/raw_" in norm_f and norm_f.endswith(".csv")) or (norm_f.endswith("mars_data.json") or norm_f.endswith("kot_data.json")):
                if os.path.exists(f) and os.path.getsize(f) > 1024 * 500:  # > 500 KB
                    rel = os.path.relpath(f, self.root_dir)
                    self.results["phase3_clean_code"]["warnings"].append(
                        f"Rule #16/24 Token Guard: {rel} ({os.path.getsize(f)//1024} KB) is a heavy data asset. "
                        f"Direct inspection is forbidden; aggregate via 'sys_cli track ftrack --summary'."
                    )

        # 2. Python clean code AST checks
        for f in files:
            if f.endswith(".py"):
                try:
                    with open(f, "r", encoding="utf-8") as fh:
                        content = fh.read()
                    tree = ast.parse(content, filename=f)
                    rel = os.path.relpath(f, self.root_dir)
                    for node in ast.walk(tree):
                        if isinstance(node, ast.ExceptHandler):
                            # Check bare except
                            if node.type is None:
                                self.results["phase3_clean_code"]["passed"] = False
                                self.results["phase3_clean_code"]["errors"].append(
                                    f"{rel}:{node.lineno}: Banned bare except handler detected"
                                )
                            # Check pass-only except
                            elif len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                                if "test" not in f:
                                    self.results["phase3_clean_code"]["warnings"].append(
                                        f"{rel}:{node.lineno}: Silent exception swallowing (except: pass) detected"
                                    )
                except (SyntaxError, ValueError, OSError, RecursionError) as err:
                    self.results["phase3_clean_code"]["warnings"].append(
                        f"{os.path.relpath(f, self.root_dir)}: clean-code AST scan skipped: {err.__class__.__name__}: {err}"
                    )

    def run_phase4_tests(self, files: List[str]) -> None:
        """Phase 4: Run targeted tests if any test files are associated.

        Only files following the suite convention (test_*.py under
        and_os/tests) are executed — runners/utilities (e.g. run_tests.py)
        are never invoked as tests. The hermetic venv interpreter is used
        so the suite runs on the Golden Stack regardless of how verify
        itself was launched.

        M-M3 (audit 13.14): the per-file `[interpreter, tf]` script run
        was VACUOUS for the majority of the suite — pytest-style test
        files (no __main__ guard) executed NOTHING and exited 0, counted
        as passed (measured: >=159 of 296 files ran zero tests; the
        daily safety-net silently no-oped). The phase now composes the
        canonical runner (run_tests.py): ONE pytest process over the
        targeted files, with the suite's own zone isolation (the two
        I-1 zones must never share a pytest process — P11 collision
        class) and collection semantics. Per-file granularity is the
        accepted trade: a red batch names the failing file in its output
        tail (kept below, the 29.11 diagnosability contract)."""
        test_files = [
            f for f in files
            if os.path.basename(f).startswith("test_") and f.endswith(".py")
        ]
        if not test_files:
            return
        test_env = os.environ.copy()
        # 29.11 (supervisor deep check, the operator GO): hermetic root for unit
        # tests. The supervisor is launched by launchd
        # (com.and_os.core_supervisor) with AND_VAULT_ROOT in its env;
        # child_process_env() inherits it into EVERY cron child, and the core
        # resolver honors AND_VAULT_ROOT over AND_ROOT — so
        # test_invalid_explicit_and_root_fails_closed (which shadows only
        # AND_ROOT) failed deterministically under the supervisor and passed
        # from a plain shell (repro: 6 tests, same assert both ways). Strip
        # the root overrides: the canonical root is discovered by marker
        # files (root_config), never by an inherited ambient variable.
        for var in ("AND_VAULT_ROOT", "AND_ROOT", "PULSAR_ROOT"):
            test_env.pop(var, None)
        test_env["PYTHONPATH"] = f"{self.root_dir}:{test_env.get('PYTHONPATH', '')}"
        test_env["PYTHONDONTWRITEBYTECODE"] = "1"
        venv_python = os.path.join(self.root_dir, "and_os", ".venv", "bin", "python")
        interpreter = venv_python if os.path.exists(venv_python) else sys.executable
        runner = os.path.join(self.root_dir, "and_os", "bin", "run_tests.py")
        try:
            # The timeout scales with the batch (pytest startup + the
            # files' own runtime); the floor covers a cold single-file run.
            cmd = [interpreter, runner, *test_files]
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True,
                               timeout=120 + 60 * len(test_files),
                               env=test_env, cwd=self.root_dir)
            self.results["phase4_tests"]["tests_run"] += len(test_files)
            if p.returncode != 0:
                self.results["phase4_tests"]["passed"] = False
                rel = ", ".join(os.path.relpath(tf, self.root_dir)
                                for tf in test_files)
                # 29.11 (supervisor check, the operator GO): capture the child
                # output tail so a flaky failure is diagnosable from the
                # daemon log (previously only the exit code was kept and
                # the test_root_and_state_provenance flakes were invisible).
                detail = " ".join(
                    l.strip() for l in (p.stdout or p.stderr or "").splitlines()
                    if l.strip())
                self.results["phase4_tests"]["errors"].append(
                    f"{rel}: test batch failed with code {p.returncode}"
                    + (f" — {detail[-400:]}" if detail else ""))
        except (OSError, subprocess.SubprocessError) as e:
            self.results["phase4_tests"]["passed"] = False
            self.results["phase4_tests"]["errors"].append(
                f"{len(test_files)} test file(s): execution error: {e}")

    def run_phase5_security(self, files: List[str]) -> None:
        """Phase 5: Secret & Security Scan (Credentials + Command Injection + Eval/Exec)."""
        for f in files:
            rel = os.path.relpath(f, self.root_dir)
            parts = set(rel.split(os.sep))
            if parts & IGNORE_DIRS:
                continue
            try:
                with open(f, "r", encoding="utf-8", errors="ignore") as fh:
                    content = fh.read()
                    lines = content.splitlines()

                # 1. Regex secrets check
                for idx, line in enumerate(lines, 1):
                    for pattern in SECRET_PATTERNS:
                        if not pattern.search(line):
                            continue
                        # Canary marker parity with security_scan.py
                        # (F3 07.12): marked fixtures are tagged there and
                        # excluded from the gate here, same +/-1 window.
                        window = " ".join(lines[max(0, idx - 2):idx + 1])
                        if CANARY_MARKER_RE.search(window):
                            continue
                        self.results["phase5_security"]["passed"] = False
                        self.results["phase5_security"]["errors"].append(
                            f"{rel}:{idx}: Potential exposed secret or token detected"
                        )

                # 2. Python AST Security Check (Eval/Exec, shell=True injection)
                if f.endswith(".py"):
                    try:
                        tree = ast.parse(content, filename=f)
                        for node in ast.walk(tree):
                            line_idx = getattr(node, "lineno", 1) - 1
                            line_text = lines[line_idx] if 0 <= line_idx < len(lines) else ""
                            if "# nosec" in line_text or "# sec-ignore" in line_text:
                                continue

                            if isinstance(node, ast.Call):
                                func_name = ""
                                if isinstance(node.func, ast.Name):
                                    func_name = node.func.id
                                elif isinstance(node.func, ast.Attribute):
                                    func_name = node.func.attr

                                if func_name in ("eval", "exec") and "test" not in rel:
                                    self.results["phase5_security"]["passed"] = False
                                    self.results["phase5_security"]["errors"].append(
                                        f"{rel}:{node.lineno}: Banned {func_name}() invocation detected"
                                    )

                                if isinstance(node.func, ast.Attribute) and node.func.attr in ("run", "Popen"):
                                    for kw in node.keywords:
                                        if kw.arg == "shell" and getattr(kw.value, "value", False) is True:
                                            arg0 = node.args[0] if node.args else None
                                            if isinstance(arg0, (ast.JoinedStr, ast.BinOp)):
                                                self.results["phase5_security"]["passed"] = False
                                                self.results["phase5_security"]["errors"].append(
                                                    f"{rel}:{node.lineno}: Unsafe dynamic shell=True subprocess invocation"
                                                )
                    except (IndexError, AttributeError, TypeError) as err:
                        sys.stderr.write(
                            f"[quick_verify] Notice: security AST scan partial failure ({rel}): {err.__class__.__name__}\n"
                        )
            except (SyntaxError, ValueError, OSError, RecursionError) as err:
                sys.stderr.write(
                    f"[quick_verify] Notice: security AST scan skipped for {rel}: {err.__class__.__name__}\n"
                )

    def run_phase6_diff(self) -> None:
        """Phase 6: Diff Hygiene & Size Analysis (Sovereign Vault Aware)."""
        git_dir = os.path.join(self.root_dir, ".git")
        if os.path.exists(git_dir):
            try:
                cmd = ["git", "diff", "--shortstat"]
                p = subprocess.run(cmd, cwd=self.root_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                if p.returncode == 0 and p.stdout.strip():
                    # Format: "X files changed, Y insertions(+), Z deletions(-)"
                    m = re.search(r"(\d+)\s+file[s]?\s+changed", p.stdout)
                    if m:
                        self.results["phase6_diff"]["files_changed"] = int(m.group(1))
                    m_ins = re.search(r"(\d+)\s+insertion[s]?\(\+\)", p.stdout)
                    if m_ins:
                        self.results["phase6_diff"]["lines_added"] = int(m_ins.group(1))
                    m_del = re.search(r"(\d+)\s+deletion[s]?\(-\)", p.stdout)
                    if m_del:
                        self.results["phase6_diff"]["lines_removed"] = int(m_del.group(1))
                    return
            except (OSError, subprocess.SubprocessError, ValueError) as err:
                sys.stderr.write(
                    f"[quick_verify] Notice: git diff --stat failed ({err.__class__.__name__}); diff metrics skipped\n"
                )

        # Fallback for sovereign vault: count recent files in and_os modified in last 24h
        try:
            recent_count = len(self.get_staged_or_modified_files())
            self.results["phase6_diff"]["files_changed"] = recent_count
            self.results["phase6_diff"]["lines_added"] = 0
            self.results["phase6_diff"]["lines_removed"] = 0
        except OSError as err:
            sys.stderr.write(
                f"[quick_verify] Notice: diff fallback count failed ({err.__class__.__name__}); files_changed=0\n"
            )

    def run_phase7_memory(self) -> None:
        """Phase 7: Closed-Loop Memory & Knowledge Integrity Guard."""
        import json
        db_path = os.path.join(self.root_dir, "Clippings", "quick_knowledge_db.json")
        engineers_dir = os.path.join(self.root_dir, "Nero", "knowledge", "engineers")

        if not os.path.exists(db_path):
            # In standalone kernel / open-source edition, knowledge vault may not be mounted
            if not os.path.exists(os.path.join(self.root_dir, "Nero")):
                self.results["phase7_memory"]["passed"] = True
                self.results["phase7_memory"]["items_count"] = 0
                self.results["phase7_memory"]["canary"] = {"skipped": "standalone kernel (no knowledge vault)"}
                return
            self.results["phase7_memory"]["passed"] = False
            self.results["phase7_memory"]["canary"] = {"skipped": "missing quick_knowledge_db.json"}
            self.results["phase7_memory"]["errors"].append("Missing Clippings/quick_knowledge_db.json index file.")
            return

        try:
            with open(db_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list) or len(data) == 0:
                self.results["phase7_memory"]["passed"] = False
                self.results["phase7_memory"]["errors"].append("quick_knowledge_db.json is empty or corrupt.")
                return
            self.results["phase7_memory"]["items_count"] = len(data)

            # Verify that learned empirical notes are indexed
            if os.path.exists(engineers_dir):
                eng_files = [f[:-3] for f in os.listdir(engineers_dir) if f.endswith(".md") and not f.startswith(".")]
                indexed_ids = {item.get("id") for item in data}
                missing = [ef for ef in eng_files if ef not in indexed_ids]
                if missing:
                    self.results["phase7_memory"]["passed"] = False
                    self.results["phase7_memory"]["errors"].append(f"Learned patterns unindexed: {', '.join(missing[:3])}")
        except Exception as e:
            self.results["phase7_memory"]["passed"] = False
            self.results["phase7_memory"]["errors"].append(f"Failed to read quick_knowledge_db.json: {e}")

        # R1 memory canary (guide-analysis 22.11): deterministic store-to-
        # retrieve proof that the memory layer is effective, not merely
        # populated. The canary cleans up after itself (note -> .trash,
        # index entry removed), so it leaves no residue.
        try:
            from and_os.bin.memory_canary import run_memory_canary
            canary = run_memory_canary(vault_root=self.root_dir)
            self.results["phase7_memory"]["canary"] = canary
            if canary.get("status") != "pass":
                self.results["phase7_memory"]["passed"] = False
                self.results["phase7_memory"]["errors"].append(
                    f"Memory canary FAILED (memory populated but not effective): "
                    f"{canary.get('errors')}"
                )
        except Exception as e:
            # A canary crash must not be silent: the gate goes red with a reason.
            crash_msg = f"Memory canary crashed: {e}"
            self.results["phase7_memory"]["canary"] = {"status": "fail", "errors": [str(e)]}
            self.results["phase7_memory"]["passed"] = False
            self.results["phase7_memory"]["errors"].extend([crash_msg])


    def run_phase8_rules_freshness(self) -> None:
        """Phase 8: Rules Fast Index Freshness Gate & Release Ledger Parity Gate."""
        # 1. Rules Fast Index verification
        compiler_script = os.path.join(self.root_dir, "and_os", "bin", "rules_compiler.py")
        rules_fast_index = os.path.join(self.root_dir, "and_os", "etc", "rules_fast_index.json")
        system_md = os.path.join(self.root_dir, "SYSTEM.md")

        if os.path.exists(compiler_script) and os.path.exists(system_md):
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("rules_compiler", compiler_script)
                rc_mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(rc_mod)
                ok, msg = rc_mod.verify_rules_freshness()
                self.results["phase8_rules"] = {
                    "passed": ok,
                    "message": msg,
                    "errors": [] if ok else [msg]
                }
                if not ok:
                    # Proactively auto-compile to heal the drift
                    rc_mod.compile_rules_index()
                    self.results["phase8_rules"]["passed"] = True
                    self.results["phase8_rules"]["message"] = f"{msg} -> 🟢 AUTO-HEALED (recompiled)"
                    self.results["phase8_rules"]["errors"] = []
            except Exception as e:
                self.results["phase8_rules"] = {
                    "passed": False,
                    "message": f"Rules verification failed: {e}",
                    "errors": [str(e)]
                }
        elif os.path.exists(rules_fast_index):
            # Standalone mode: index file exists and is valid
            self.results["phase8_rules"] = {
                "passed": True,
                "message": "Standalone mode: verified rules_fast_index.json structure",
                "errors": []
            }

        # 2. Release Ledger Parity Gate (<0.002s)
        # Standalone detection (the phase-8 part-1 idiom): the export
        # PRUNES the staged ledger to the published set (step 3.7), so
        # the parity target (the system.json-matching ledger entry) is
        # structurally absent in a standalone package — parity is NOT
        # APPLICABLE there, and failing would be a false red for every
        # package consumer. In the vault (SYSTEM.md present) the gate
        # runs fail-closed exactly as designed (R-2, 13.12).
        if os.path.exists(system_md):
            try:
                from and_os.lib.core.release_ledger import verify_release_parity
                ok, parity_msg = verify_release_parity()
                if not ok:
                    self.results["phase8_rules"]["passed"] = False
                    self.results["phase8_rules"]["errors"].append(f"Release Ledger Parity Violation: {parity_msg}")
            except (ImportError, OSError, ValueError) as err:
                # Fail-closed: a parity gate that cannot run is reported, not silently passed.
                self.results["phase8_rules"]["passed"] = False
                self.results["phase8_rules"]["errors"].append(
                    f"Release Ledger Parity check unavailable: {err.__class__.__name__}: {err}"
                )
        else:
            self.results["phase8_rules"].setdefault("message", "")
            self.results["phase8_rules"]["message"] += (
                " | Standalone: ledger parity N/A (the published "
                "ledger is pruned to the public set)")

    def run_phase9_port_map(self) -> None:
        """Phase 9: Canonical Port Map Gate (C16).

        Validates and_os/etc/port_map.json: no double allocation, parity
        with services.json (supervised SSoT), and that every supervised
        local service is actually listening.

        Standalone mode (published/foreign checkout): the local port
        registry is not shipped with the open-source package (it carries
        local-only service allocations), so a missing registry skips the
        phase with a visible notice instead of failing closed — the port
        gate is not in the standalone strict list (zero-leak protocol
        §2.3: strict in standalone = Phases 0-5 + 8). In the sovereign
        vault the registry must exist: a corrupt one still fails closed
        via check_port_map.
        """
        port_map_path = os.path.join(self.root_dir, "and_os", "etc", "port_map.json")
        services_path = os.path.join(self.root_dir, "and_os", "etc", "services.json")
        if not os.path.exists(port_map_path):
            self.results["phase9_port_map"] = {
                "passed": True,
                "errors": [],
                "ports_checked": 0,
                "skipped": "standalone checkout: port_map.json not shipped (local-only registry)"
            }
            return
        ok, errors, checked = check_port_map(port_map_path, services_path)
        self.results["phase9_port_map"] = {
            "passed": ok,
            "errors": errors,
            "ports_checked": checked
        }

    def run_phase10_pycache(self) -> None:
        """Phase 10: Bytecode Hygiene Sweep (R-5, 20.11; 03.12 W-P10QUAR).

        The sovereign vault must never accumulate __pycache__. The known
        writer (Blender embedded python, S-19) ignores every env guard, so a
        detection-only gate would stay RED forever on every suite window and
        desensitize the operator (owner decision 03.12: auto-quarantine over
        permanent RED). This phase is now a self-healing sweep: every found
        __pycache__ is moved to the canonical home trash (Rule #53:
        move-never-delete) and the phase PASSES with a visible quarantine
        count — the count is the early-warning signal for any NEW writer.
        A failed quarantine move is the only blocking defect (the vault
        would still be dirty). Allowed zones (interpreter / dependency /
        trash trees) are skipped and never quarantined.
        """
        allowed = {".venv", "venv", "node_modules", ".trash", "Trash",
                   ".git", ".archive", ".space", ".obsidian"}
        found = []
        for root, dirs, _files in os.walk(self.root_dir):
            dirs[:] = [d for d in dirs if d not in allowed]
            if "__pycache__" in dirs:
                rel = os.path.relpath(os.path.join(root, "__pycache__"), self.root_dir)
                found.append(rel)
        # Collect first, quarantine second: never mutate the tree
        # mid-walk. No cap here (the R-5 report cap was for the error
        # list only) - the invariant must be actually enforced for every
        # leak, not 25 of N.
        # 03.12 W-FIX2: the move+prune mechanics live in the shared
        # and_os/lib/vfs/pycache_quarantine.py SSoT (also consumed by
        # the cg_workspace blender_adapter sweep) - one quarantine
        # semantic, one cap, one zone. Lazy import: no module-order
        # coupling (house pattern).
        from and_os.lib.vfs import pycache_quarantine as _pq
        summary = _pq.quarantine_pycache_dirs(
            [(os.path.join(self.root_dir, rel), rel) for rel in found],
            zone=self.quarantine_root or _pq.DEFAULT_ZONE)
        errors = [
            f"__pycache__ quarantine FAILED (vault still dirty): "
            f"{f['path']}: {f['error']}" for f in summary["failed"]]
        self.results["phase10_pycache"] = {
            "passed": not errors,
            "errors": errors,
            "pycache_dirs": len(found),
            "quarantined": len(summary["quarantined"]),
            "quarantined_paths": summary["quarantined"],
        }

    def run_phase11_doc_index_freshness(self) -> None:
        """Phase 11: SSoT doc line-index freshness gate (T10, 23.11).

        R7 (W-PATH-AUDIT-1211, GO 11.12): upgraded from RED-on-purpose to
        SELF-HEALING (the phase-8 rules-index precedent) — a stale index
        is auto-rebuilt in-phase, the manual 'explicit act' contract is
        retired. Absent script AND index = standalone mode -> skip (green).
        """
        self.results["phase11_doc_index"] = {
            "passed": True, "errors": [], "skipped": False}
        script = os.path.join(self.root_dir, "and_os", "bin",
                              "doc_line_index.py")
        index = os.path.join(self.root_dir, "and_os", "etc",
                             "doc_line_index.json")
        if not (os.path.exists(script) and os.path.exists(index)):
            self.results["phase11_doc_index"]["skipped"] = True
            return
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "doc_line_index_under_verify", script)
            dli = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(dli)
            ok, msg = dli.verify_freshness(self.root_dir)
            if not ok:
                dli.build_index(self.root_dir, out_path=index)
                ok2, msg2 = dli.verify_freshness(self.root_dir)
                self.results["phase11_doc_index"]["message"] = (
                    f"{msg} -> {'AUTO-HEALED (rebuilt)' if ok2 else msg2}")
                self.results["phase11_doc_index"]["passed"] = ok2
                if not ok2:
                    self.results["phase11_doc_index"]["errors"].append(
                        f"Doc line-index stale and heal failed: {msg2}")
            else:
                self.results["phase11_doc_index"]["message"] = msg
        except (OSError, ValueError) as err:
            self.results["phase11_doc_index"]["passed"] = False
            self.results["phase11_doc_index"]["errors"].append(
                f"Doc line-index check unavailable: "
                f"{err.__class__.__name__}: {err}")

    def run_phase12_code_index_freshness(self) -> None:
        """Phase 12: SSoT code symbol-index freshness gate (T10 ext, 25.11).

        R7 (W-PATH-AUDIT-1211, GO 11.12): upgraded from RED-on-purpose to
        SELF-HEALING (the phase-8 rules-index precedent, phase 11 mirror)
        — a stale index is auto-rebuilt in-phase. Absent script AND index
        = standalone mode -> skip (green).
        """
        self.results["phase12_code_index"] = {
            "passed": True, "errors": [], "skipped": False}
        script = os.path.join(self.root_dir, "and_os", "bin",
                              "code_line_index.py")
        index = os.path.join(self.root_dir, "and_os", "etc",
                             "code_line_index.json")
        if not (os.path.exists(script) and os.path.exists(index)):
            self.results["phase12_code_index"]["skipped"] = True
            return
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "code_line_index_under_verify", script)
            cli = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cli)
            ok, msg = cli.verify_freshness(self.root_dir)
            if not ok:
                cli.build_index(self.root_dir, out_path=index)
                ok2, msg2 = cli.verify_freshness(self.root_dir)
                self.results["phase12_code_index"]["message"] = (
                    f"{msg} -> {'AUTO-HEALED (rebuilt)' if ok2 else msg2}")
                self.results["phase12_code_index"]["passed"] = ok2
                if not ok2:
                    self.results["phase12_code_index"]["errors"].append(
                        f"Code symbol-index stale and heal failed: {msg2}")
            else:
                self.results["phase12_code_index"]["message"] = msg
        except (OSError, ValueError) as err:
            self.results["phase12_code_index"]["passed"] = False
            self.results["phase12_code_index"]["errors"].append(
                f"Code symbol-index check unavailable: "
                f"{err.__class__.__name__}: {err}")

    def run_phase13_metadata_freshness(self) -> None:
        """Phase 13: governance-doc `updated:` frontmatter auto-bump
        (W-PATH-AUDIT-1211 R8, 11.12; the phase-8 auto-compile precedent:
        the pre-commit filter is the daily chain that keeps the declared
        update dates honest). ROUTING.md `reviewed:` is report-only — a
        semantic stamp is never auto-written (honesty invariant).
        """
        self.results["phase13_metadata"] = {
            "passed": True, "errors": [], "skipped": False}
        script = os.path.join(self.root_dir, "and_os", "bin",
                              "metadata_freshness.py")
        if not os.path.exists(script):
            self.results["phase13_metadata"]["skipped"] = True
            return
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "metadata_freshness_under_verify", script)
            mf = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mf)
            # Standalone detection (the phase-9/11/12 idiom): the
            # phase keys on the BUMP targets — the docs it auto-bumps
            # are never shipped in the package (the review-only
            # ROUTING.md IS whitelisted, and a fresh checkout resets
            # every mtime, making its staleness signal an artifact).
            # "missing field" on an ABSENT doc is a structural
            # artifact, not a metadata defect; the vault always
            # carries its bump-target docs, so the fail-closed
            # semantics are preserved exactly where they matter
            # (v1.8.0 E2E: the standalone false red).
            _bump_targets = [os.path.join(self.root_dir, t)
                             for t in mf.BUMP_TARGETS]
            if not any(os.path.exists(t) for t in _bump_targets):
                self.results["phase13_metadata"]["skipped"] = True
                self.results["phase13_metadata"]["message"] = (
                    "Standalone: no bump-target governance docs shipped")
                return
            report = mf.apply_bumps(self.root_dir)
            parts = []
            if report.get("bumped"):
                parts.append("AUTO-BUMPED: " + ", ".join(
                    e["file"] for e in report["bumped"]))
            if report.get("review_overdue"):
                parts.append("review overdue: " + ", ".join(
                    e["file"] for e in report["review_overdue"]))
            if not parts:
                parts.append(f"fresh ({len(report.get('fresh', []))} docs)")
            self.results["phase13_metadata"]["message"] = "; ".join(parts)
            if report.get("unreadable") or report.get("missing_field"):
                # a governance doc without the declared field is a real
                # metadata defect (the phase exists to keep it honest)
                self.results["phase13_metadata"]["passed"] = False
                self.results["phase13_metadata"]["errors"].extend(
                    report.get("unreadable", []))
                self.results["phase13_metadata"]["errors"].extend(
                    f"missing updated:/reviewed: field: {f}"
                    for f in report.get("missing_field", []))
        except (OSError, ValueError) as err:
            self.results["phase13_metadata"]["passed"] = False
            self.results["phase13_metadata"]["errors"].append(
                f"Metadata freshness check unavailable: "
                f"{err.__class__.__name__}: {err}")

    def verify(self) -> Dict[str, Any]:
        t0 = time.time()
        files = self.get_staged_or_modified_files()

        self.run_phase0_toolchain()
        self.run_phase1_syntax(files)
        self.run_phase2_types(files)
        self.run_phase3_clean_code(files)
        self.run_phase4_tests(files)
        self.run_phase5_security(files)
        self.run_phase6_diff()
        self.run_phase7_memory()
        self.run_phase8_rules_freshness()
        self.run_phase9_port_map()
        self.run_phase10_pycache()
        self.run_phase11_doc_index_freshness()
        self.run_phase12_code_index_freshness()
        self.run_phase13_metadata_freshness()

        elapsed = round(time.time() - t0, 3)

        passed = (
            self.results["phase0_toolchain"]["passed"]
            and self.results["phase1_syntax"]["passed"]
            and self.results["phase3_clean_code"]["passed"]
            and self.results["phase4_tests"]["passed"]
            and self.results["phase5_security"]["passed"]
            and self.results["phase7_memory"]["passed"]
            and self.results["phase8_rules"]["passed"]
            and self.results["phase9_port_map"]["passed"]
            and self.results["phase10_pycache"]["passed"]
            and self.results["phase11_doc_index"]["passed"]
            and self.results["phase12_code_index"]["passed"]
            and self.results["phase13_metadata"]["passed"]
        )

        return {
            "passed": passed,
            "elapsed_seconds": elapsed,
            "scanned_files_count": len(files),
            "results": self.results
        }


def format_report(summary: Dict[str, Any]) -> str:
    res = summary["results"]
    status_icon = "🟢 ALL PHASES PASSED" if summary["passed"] else "🔴 VERIFICATION FAILED"

    p0_str = "🟢 PASS (3.12.11 LTS)" if res.get("phase0_toolchain", {}).get("passed") else "🔴 FAIL"
    p1_str = "🟢 PASS" if res["phase1_syntax"]["passed"] else "🔴 FAIL"
    warn_count = len(res["phase2_types"]["warnings"])
    p2_str = "🟢 PASS" if warn_count == 0 else f"🟡 {warn_count} warnings"
    p3_str = "🟢 PASS" if res["phase3_clean_code"]["passed"] else "🔴 FAIL"
    p4_str = f"🟢 {res['phase4_tests']['tests_run']} run" if res["phase4_tests"]["passed"] else "🔴 FAIL"
    p5_str = "🟢 PASS" if res["phase5_security"]["passed"] else "🔴 FAIL"
    diff_str = f"{res['phase6_diff']['files_changed']} files (+{res['phase6_diff']['lines_added']}/-{res['phase6_diff']['lines_removed']})"
    p7_str = f"🟢 PASS ({res['phase7_memory']['items_count']} items)" if res["phase7_memory"]["passed"] else "🔴 FAIL"
    p9 = res["phase9_port_map"]
    if p9.get("skipped"):
        p9_str = "🟡 SKIP (standalone: port map not shipped)"
    elif p9["passed"]:
        p9_str = f"🟢 PASS ({p9['ports_checked']} ports)"
    else:
        p9_str = "🔴 FAIL"
    p10 = res.get("phase10_pycache", {})
    if not p10.get("passed", True):
        p10_str = "🔴 FAIL (quarantine error)"
    elif p10.get("quarantined"):
        # Self-healed (03.12 W-P10QUAR): the vault is clean; the visible
        # count is the early-warning signal for a recurring/new writer.
        p10_str = f"🟢 PASS ({p10['quarantined']} quarantined)"
    else:
        p10_str = "🟢 PASS"
    p11 = res.get("phase11_doc_index", {})
    if p11.get("skipped"):
        p11_str = "🟡 SKIP (standalone: no doc index)"
    elif p11.get("passed"):
        p11_str = "🟢 PASS"
    else:
        p11_str = "🔴 FAIL"
    p12 = res.get("phase12_code_index", {})
    if p12.get("skipped"):
        p12_str = "🟡 SKIP (standalone: no code index)"
    elif p12.get("passed"):
        p12_str = "🟢 PASS"
    else:
        p12_str = "🔴 FAIL"
    p13 = res.get("phase13_metadata", {})
    if p13.get("skipped"):
        p13_str = "🟡 SKIP (standalone)"
    elif p13.get("passed"):
        p13_str = "🟢 PASS"
    else:
        p13_str = "🔴 FAIL"

    lines = [
        "┌─────────────────────────────────────────────────────────────┐",
        f"│  🔍 Quick Verification Loop (Pre-Flight 13-Phase)  {summary['elapsed_seconds']}s   │",
        "├─────────────────────────────────────────────────────────────┤",
        f"│  Overall Status   : {status_icon:<39} │",
        f"│  Files Scanned    : {summary['scanned_files_count']:<39} │",
        "├─────────────────────────────────────────────────────────────┤",
        f"│  Phase 0: Toolchain Parity : {p0_str:<32} │",
        f"│  Phase 1: Syntax & Build   : {p1_str:<32} │",
        f"│  Phase 2: Types & Lint     : {p2_str:<32} │",
        f"│  Phase 3: Clean Code Guard : {p3_str:<32} │",
        f"│  Phase 4: Targeted Tests   : {p4_str:<32} │",
        f"│  Phase 5: Security Scan    : {p5_str:<32} │",
        f"│  Phase 6: Diff Delta       : {diff_str:<32} │",
        f"│  Phase 7: Memory Loop      : {p7_str:<32} │",
        f"│  Phase 8: Rules Freshness  : {('🟢 PASS' if res.get('phase8_rules', {}).get('passed') else '🔴 FAIL'):<32} │",
        f"│  Phase 9: Port Map Gate    : {p9_str:<32} │",
        f"│  Phase 10: Bytecode Sweep  : {p10_str:<32} │",
        f"│  Phase 11: Doc Index Fresh : {p11_str:<32} │",
        f"│  Phase 12: Code Index Fresh: {p12_str:<32} │",
        f"│  Phase 13: Metadata Fresh  : {p13_str:<32} │",
        "└─────────────────────────────────────────────────────────────┘"
    ]

    # Append errors if any
    all_errors = (
        res["phase1_syntax"]["errors"]
        + res["phase3_clean_code"]["errors"]
        + res["phase4_tests"]["errors"]
        + res["phase5_security"]["errors"]
        + res["phase7_memory"]["errors"]
        + res["phase9_port_map"]["errors"]
        + res.get("phase10_pycache", {}).get("errors", [])
        + res.get("phase11_doc_index", {}).get("errors", [])
        + res.get("phase12_code_index", {}).get("errors", [])
    )
    if all_errors:
        lines.append("\n🚨 CRITICAL DEFECTS:")
        for err in all_errors[:10]:
            lines.append(f"  • {err}")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="AnD os Quick Pre-Flight Verification Loop")
    parser.add_argument("paths", nargs="*", help="Optional file or folder paths to verify")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON format")
    parser.add_argument("--verbose", "-v", action="store_true", help="Detailed debug output")
    args = parser.parse_args()

    vault_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
    verifier = QuickVerifier(root_dir=vault_root, target_paths=args.paths, verbose=args.verbose)
    summary = verifier.verify()

    if args.json:
        import json
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(format_report(summary))

    sys.exit(0 if summary["passed"] else 1)


if __name__ == "__main__":
    main()
