#!/usr/bin/env python3
"""
sec_audit.py - Security Audit & OWASP Top-10 / Injection Scanner for AnD os.
Performs AST and heuristic analysis on Python, Swift, Shell, and Web codebase for:
  - Command Injection (subprocess with shell=True, os.system, eval/exec)
  - OWASP A01: Broken Access Control & SSRF (unvalidated external requests)
  - OWASP A03: Injection (SQL string concatenation, unescaped queries)
  - OWASP A07: Secrets & Credentials (hardcoded API keys, tokens, missing Keychain)
  - OWASP A09: Security Logging (passwords or tokens leaked into log statements)
  - Path Traversal (unvalidated relative directory traversal)
"""

import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
import json
import os
import ast
import re
import time
import argparse
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

VAULT_ROOT_DEFAULT = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", ".."))
THREAT_DB_DEFAULT = os.path.join(VAULT_ROOT_DEFAULT, "and_os", "etc",
                                 "threat_db.json")
GLOBAL_OPENCODE_CONFIG = os.path.expanduser(
    "~/.config/opencode/opencode.json")
# and_os/etc config files that are scan OUTPUTS or the DB itself:
# self-referential, excluded (same precedent as the baseline self-exclusion).
ETC_CONFIG_EXEMPT = {"security_baseline.json", "threat_db.json"}
_SPAN_REDACT_RE = re.compile(r"[A-Za-z0-9+/_=\-]{24,}")

# Dangerous constructs in Python AST
COMMAND_INJECTION_CALLS = {"system", "popen", "popen2", "popen3", "popen4"}

# Regex heuristics for fast multi-language scanning
SQLI_PATTERN = re.compile(r"""(?:["']\s*(?:SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|DROP\s+TABLE|ALTER\s+TABLE)\s+.*(?:%s|format\(|\+\s*[a-zA-Z_]|\{\w+\})|cursor\.execute\s*\(f?["'].*\{)""", re.IGNORECASE)
SECRET_ASSIGN_PATTERN = re.compile(r"""(?i)(?:api_key|secret|password|auth_token|access_token|private_key)\s*=\s*['\"][a-zA-Z0-9_\-\.]{8,}['\"]""")
SSRF_PATTERN = re.compile(r"""(?:requests\.(?:get|post|put|delete)|urllib\.request\.urlopen|aiohttp\.ClientSession)\s*\(\s*(?:request\.|params|args|url)""", re.IGNORECASE)
LOG_LEAK_PATTERN = re.compile(r"""(?:log(?:ging)?\.(?:debug|info|warn|warning|error)|print)\s*\(.*(?:password|token|secret|key|cred).*=.*\)""", re.IGNORECASE)

class SecurityAuditor:
    def __init__(self, target_dir: str):
        self.target_dir = Path(target_dir).resolve()
        self.findings = []
        self.files_scanned = 0

    def audit_python_ast(self, file_path: Path):
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            tree = ast.parse(content, filename=str(file_path))
            lines = content.splitlines()
        except Exception:
            return

        rel_path = file_path.relative_to(self.target_dir)

        for node in ast.walk(tree):
            start_l = getattr(node, "lineno", 1) - 1
            end_l = getattr(node, "end_lineno", start_l + 1)
            node_lines = "\n".join(lines[start_l:end_l])
            if "# nosec" in node_lines or "# sec-ignore" in node_lines:
                continue

            # 1. Check eval / exec
            if isinstance(node, ast.Call):
                func_name = ""
                if isinstance(node.func, ast.Name):
                    func_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    func_name = node.func.attr

                if func_name in ("eval", "exec"):
                    self.findings.append({
                        "file": str(rel_path),
                        "line": node.lineno,
                        "severity": "CRITICAL",
                        "rule": "BANNED_EXEC_EVAL",
                        "desc": f"Direct use of {func_name}() allows arbitrary code execution"
                    })

                # 2. Check os.system / os.popen
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    if node.func.value.id == "os" and node.func.attr in COMMAND_INJECTION_CALLS:
                        self.findings.append({
                            "file": str(rel_path),
                            "line": node.lineno,
                            "severity": "HIGH",
                            "rule": "INSECURE_OS_CALL",
                            "desc": f"os.{node.func.attr}() is vulnerable to shell injection; use subprocess with list arguments"
                        })

                # 3. Check subprocess.*(..., shell=True)
                if isinstance(node.func, ast.Attribute):
                    if node.func.attr in ("run", "Popen", "call", "check_output", "check_call"):
                        for kw in node.keywords:
                            if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                                # Inspect first arg for f-string or string formatting
                                arg0 = node.args[0] if node.args else None
                                is_dyn = isinstance(arg0, (ast.JoinedStr, ast.BinOp))
                                self.findings.append({
                                    "file": str(rel_path),
                                    "line": node.lineno,
                                    "severity": "CRITICAL" if is_dyn else "HIGH",
                                    "rule": "SHELL_TRUE_INJECTION",
                                    "desc": "subprocess called with shell=True" + (" and dynamic string interpolation!" if is_dyn else "")
                                })

    def audit_file_heuristics(self, file_path: Path):
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
        except Exception:
            return

        rel_path = file_path.relative_to(self.target_dir)

        for idx, line in enumerate(lines, 1):
            line_str = line.strip()
            if not line_str or line_str.startswith("#") or line_str.startswith("//"):
                continue
            if "# nosec" in line_str or "# sec-ignore" in line_str:
                continue

            # SQL Injection check (exclude ftrack API queries or test mockups)
            prev_line = lines[idx - 2] if idx >= 2 else ""
            if "session.query" not in line_str and "session.query" not in prev_line and "ftrack" not in str(file_path).lower():
                if SQLI_PATTERN.search(line_str):
                    self.findings.append({
                        "file": str(rel_path),
                        "line": idx,
                        "severity": "HIGH",
                        "rule": "OWASP_A03_SQLI",
                        "desc": "Possible SQL dynamic string concatenation detected"
                    })

            # Hardcoded Secret check
            if SECRET_ASSIGN_PATTERN.search(line_str) and "@@K:" not in line_str and "test" not in str(file_path):
                self.findings.append({
                    "file": str(rel_path),
                    "line": idx,
                    "severity": "HIGH",
                    "rule": "OWASP_A07_HARDCODED_SECRET",
                    "desc": "Plaintext secret assignment detected; store credentials via macOS Keychain (@@K:)"
                })

            # SSRF check
            if SSRF_PATTERN.search(line_str):
                self.findings.append({
                    "file": str(rel_path),
                    "line": idx,
                    "severity": "MEDIUM",
                    "rule": "OWASP_A01_POTENTIAL_SSRF",
                    "desc": "External network call using untrusted parameters; validate URL against whitelist"
                })

            # Log Leak check
            if LOG_LEAK_PATTERN.search(line_str):
                self.findings.append({
                    "file": str(rel_path),
                    "line": idx,
                    "severity": "LOW",
                    "rule": "OWASP_A09_LOG_LEAK",
                    "desc": "Potential credential or token leakage in logging output"
                })

            # Path Traversal check
            if "../" in line_str and ("open(" in line_str or "Path(" in line_str or "readFile" in line_str):
                self.findings.append({
                    "file": str(rel_path),
                    "line": idx,
                    "severity": "MEDIUM",
                    "rule": "PATH_TRAVERSAL",
                    "desc": "Direct relative directory traversal '../' detected in file operations"
                })

    def run(self) -> Dict[str, Any]:
        ignore_dirs = {".git", ".trash", "venv", ".venv", "__pycache__", "node_modules", ".obsidian", "var", "checkpoints", "vault_shadow"}
        
        for root, dirs, files in os.walk(self.target_dir):
            dirs[:] = [d for d in dirs if d not in ignore_dirs]
            for file in files:
                p = Path(root) / file
                if p.suffix in (".py", ".swift", ".js", ".ts", ".sh"):
                    self.files_scanned += 1
                    if p.suffix == ".py":
                        self.audit_python_ast(p)
                    self.audit_file_heuristics(p)

        criticals = [f for f in self.findings if f["severity"] == "CRITICAL"]
        highs = [f for f in self.findings if f["severity"] == "HIGH"]
        mediums = [f for f in self.findings if f["severity"] == "MEDIUM"]
        lows = [f for f in self.findings if f["severity"] == "LOW"]

        passed = len(criticals) == 0 and len(highs) == 0

        return {
            "passed": passed,
            "files_scanned": self.files_scanned,
            "counts": {
                "critical": len(criticals),
                "high": len(highs),
                "medium": len(mediums),
                "low": len(lows),
                "total": len(self.findings)
            },
            "findings": self.findings
        }

def print_report(res: Dict[str, Any]):
    print("=" * 65)
    print(" 🛡️  AnD os Security Audit & OWASP Top-10 / Injection Scanner")
    print("=" * 65)
    print(f" Files Scanned   : {res['files_scanned']}")
    print(f" Status          : {'🟢 PASS' if res['passed'] else '🔴 FAIL (Vulnerabilities found)'}")
    print(f" Severity Breakdown: CRITICAL: {res['counts']['critical']} | HIGH: {res['counts']['high']} | MEDIUM: {res['counts']['medium']} | LOW: {res['counts']['low']}")
    print("-" * 65)
    
    if not res["findings"]:
        print(" ✨ No security vulnerabilities or OWASP violations detected!")
    else:
        for f in res["findings"]:
            sev_icon = "🔴" if f["severity"] in ("CRITICAL", "HIGH") else ("🟡" if f["severity"] == "MEDIUM" else "ℹ️")
            print(f" {sev_icon} [{f['severity']}] {f['file']}:{f['line']} -> {f['rule']}")
            print(f"    └─ {f['desc']}")
    print("=" * 65)

# ---------------------------------------------------------------------------
# Quick tier (T5, guide-analysis 22.11): declared surfaces vs the threat DB
# ---------------------------------------------------------------------------

class _Threat:
    def __init__(self, spec: Dict[str, Any]):
        self.id = spec.get("id", "?")
        self.class_ = spec.get("class", "unknown")
        self.name = spec.get("name", "")
        self.severity = spec.get("severity", "low")
        self.scope = set(spec.get("scope", []))
        self.json_entries = bool(spec.get("json_entries", False))
        self.exempt_re = [re.compile(p, re.IGNORECASE)
                          for p in spec.get("exempt", [])]
        self.rx = re.compile(spec.get("pattern", "(?!)"), re.IGNORECASE)


def _load_threat_db(path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Loads and validates the threat DB (Rule #72 limits enforced)."""
    errors = []
    if not path or not os.path.exists(path):
        return None, [f"threat db not found: {path}"]
    try:
        size = os.path.getsize(path)
        with open(path, "r", encoding="utf-8") as fh:
            db = json.load(fh)
    except (OSError, ValueError) as err:
        return None, [f"threat db unreadable: {err}"]
    limits = db.get("limits", {}) if isinstance(db, dict) else {}
    max_threats = int(limits.get("max_threats", 500))
    max_bytes = int(limits.get("max_file_bytes", 512000))
    threats = db.get("threats", [])
    if size > max_bytes:
        return None, [f"threat db exceeds size limit "
                      f"({size} > {max_bytes} bytes); refusing to load"]
    if len(threats) > max_threats:
        return None, [f"threat db exceeds entry limit "
                      f"({len(threats)} > {max_threats}); refusing to load"]
    compiled = []
    for spec in threats:
        try:
            compiled.append(_Threat(spec))
        except (re.error, TypeError, AttributeError) as err:
            errors.append(f"threat {spec.get('id', '?')}: bad pattern: {err}")
    if errors:
        return None, errors
    return {"threats": compiled, "version": db.get("version", "?"),
            "known_accepted": db.get("known_accepted", [])}, []


# ---------------------------------------------------------------------------
# T5b (23.11): threat-db-update flow — the research command that ingests
# validated new known-threats into the DB. Cadence marker (reason) is
# machine-mandatory: incident id or "annual". The DB is a Rule #72 channel:
# limits are checked against the POST-ADD state and the write is atomic
# (S4 C-01 discipline: temp + re-validation + os.replace).
# ---------------------------------------------------------------------------
THREAT_REQUIRED_FIELDS = ("class", "name", "pattern", "scope", "severity",
                          "source", "note")
THREAT_SEVERITIES = ("low", "medium", "high", "critical")
THREAT_SCOPES = ("config", "entrypoint", "skill")
DEFAULT_MAX_UPDATE_HISTORY = 12  # bounded update log (Rule #72 class)


def _next_threat_ids(threats, count):
    existing = [int(tid.split("-")[1]) for tid in
                (str(t.get("id", "")) for t in threats)
                if re.fullmatch(r"T-\d+", tid)]
    start = max(existing, default=0) + 1
    return [f"T-{n:03d}" for n in range(start, start + count)]


def _bump_version(version):
    parts = str(version).split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return "1.0.0"
    major, minor, patch = (int(p) for p in parts)
    return f"{major}.{minor + 1}.{patch}"


def threat_db_update(specs, db_path, reason, dry_run=False):
    """Ingests validated new threats into the known-threats DB (atomic).

    All-or-nothing batch: any invalid spec rejects the whole update with
    the file left untouched. Returns
    {status: ok|error, added: [ids], errors: [...], version, updated,
     dry_run, db}.
    """
    result = {"status": "error", "added": [], "errors": [],
              "dry_run": dry_run, "db": db_path}
    if not isinstance(specs, list):
        specs = [specs]
    if not specs:
        result["errors"].append("no threat specs provided")
        return result
    reason = str(reason or "").strip()
    if not reason:
        result["errors"].append(
            "cadence reason is mandatory (incident id or 'annual')")
        return result
    try:
        with open(db_path, "r", encoding="utf-8") as fh:
            db = json.load(fh)
    except (OSError, ValueError) as err:
        result["errors"].append(f"threat db unreadable: {err}")
        return result
    if not isinstance(db, dict):
        result["errors"].append("threat db must be a JSON object")
        return result
    threats = db.get("threats", [])
    limits = db.get("limits", {}) if isinstance(db.get("limits"), dict) else {}
    max_threats = int(limits.get("max_threats", 500))
    max_bytes = int(limits.get("max_file_bytes", 512000))
    max_history = int(limits.get("max_update_history",
                                 DEFAULT_MAX_UPDATE_HISTORY))

    errors = []
    seen = set()
    for spec in threats:
        seen.add((str(spec.get("pattern", "")),
                  tuple(sorted(str(s) for s in spec.get("scope", [])))))
    entries = []
    for spec in specs:
        if not isinstance(spec, dict):
            errors.append("spec must be a JSON object")
            continue
        name = str(spec.get("name", "?"))
        missing = [f for f in THREAT_REQUIRED_FIELDS
                   if f not in spec or spec[f] in (None, "")]
        if missing:
            errors.append(f"spec '{name}' missing fields: "
                          f"{', '.join(missing)}")
            continue
        try:
            re.compile(str(spec["pattern"]))
        except re.error as err:
            errors.append(f"spec '{name}': bad pattern: {err}")
            continue
        if str(spec["severity"]) not in THREAT_SEVERITIES:
            errors.append(f"spec '{name}': bad severity "
                          f"'{spec['severity']}' (allowed: "
                          f"{', '.join(THREAT_SEVERITIES)})")
            continue
        scope = spec["scope"]
        if (not isinstance(scope, list) or not scope
                or any(s not in THREAT_SCOPES for s in scope)):
            errors.append(f"spec '{name}': bad scope {scope!r} (allowed: "
                          f"{', '.join(THREAT_SCOPES)})")
            continue
        key = (str(spec["pattern"]),
               tuple(sorted(str(s) for s in scope)))
        if key in seen:
            errors.append(f"spec '{name}': duplicate (pattern, scope) "
                          f"already in the DB")
            continue
        seen.add(key)
        entries.append(spec)
    if errors:
        result["errors"] = errors
        return result
    if len(threats) + len(entries) > max_threats:
        result["errors"].append(
            f"post-add entry count {len(threats) + len(entries)} exceeds the "
            f"declared limit ({max_threats}); update refused")
        return result
    today = time.strftime("%Y-%m-%d")
    ids = _next_threat_ids(threats, len(entries))
    new_threats = list(threats)
    for spec, tid in zip(entries, ids):
        new_threats.append({
            "id": tid,
            "class": str(spec["class"]),
            "name": str(spec["name"]),
            "pattern": str(spec["pattern"]),
            "scope": [str(s) for s in spec["scope"]],
            "severity": str(spec["severity"]),
            "added": today,
            "source": str(spec["source"]),
            "note": str(spec["note"]),
        })
    updated_db = dict(db)
    updated_db["threats"] = new_threats
    updated_db["version"] = _bump_version(db.get("version", "1.0.0"))
    updated_db["updated"] = today
    prior = db.get("updates", [])
    history = list(prior) if isinstance(prior, list) else []
    history.append({"ts": today, "reason": reason, "added": ids})
    updated_db["updates"] = (history[-max_history:]
                             if max_history > 0 else history)
    serialized = json.dumps(updated_db, ensure_ascii=False, indent=2)
    if len(serialized.encode("utf-8")) > max_bytes:
        result["errors"].append(
            f"post-add serialized size {len(serialized)} exceeds the "
            f"declared limit ({max_bytes} bytes); update refused")
        return result
    result["added"] = ids
    result["version"] = updated_db["version"]
    result["updated"] = today
    if dry_run:
        result["status"] = "ok"
        return result
    tmp_path = f"{db_path}.tmp.{os.getpid()}"
    try:
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            # re-validate the FULL payload in the temp file before the swap
            with open(tmp_path, "r", encoding="utf-8") as fh:
                json.load(fh)
            os.replace(tmp_path, db_path)
        except OSError as err:
            result["errors"].append(f"atomic write failed: {err}")
    finally:
        # on success the temp was moved away; on any failure remove the orphan
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as err:
                print(f"[sec_audit] warning: orphan temp not removed "
                      f"({tmp_path}): {err}", file=sys.stderr)
    result["status"] = "ok" if not result["errors"] else "error"
    return result


def _discover_surfaces(root: str,
                       include_global: bool) -> Dict[str, List[str]]:
    surfaces: Dict[str, List[str]] = {"config": [], "entrypoint": [],
                                      "skill": []}
    if include_global and os.path.exists(GLOBAL_OPENCODE_CONFIG):
        surfaces["config"].append(GLOBAL_OPENCODE_CONFIG)
    for rel in ("opencode.json", os.path.join(".opencode", "opencode.json")):
        p = os.path.join(root, rel)
        if os.path.exists(p):
            surfaces["config"].append(p)
    etc = os.path.join(root, "and_os", "etc")
    if os.path.isdir(etc):
        for name in sorted(os.listdir(etc)):
            if name.endswith(".json") and name not in ETC_CONFIG_EXEMPT:
                surfaces["config"].append(os.path.join(etc, name))
    bin_dir = os.path.join(root, "and_os", "bin")
    if os.path.isdir(bin_dir):
        for name in sorted(os.listdir(bin_dir)):
            if name.endswith(".py"):
                surfaces["entrypoint"].append(os.path.join(bin_dir, name))
    core = os.path.join(root, "and_os", "lib", "core")
    if os.path.isdir(core):
        for dirpath, _dirs, files in os.walk(core):
            for name in sorted(files):
                if name.endswith(".py"):
                    surfaces["entrypoint"].append(os.path.join(dirpath, name))
    skills = os.path.join(root, "and_os", "lib", "skills")
    if os.path.isdir(skills):
        for name in sorted(os.listdir(skills)):
            p = os.path.join(skills, name, "SKILL.md")
            if os.path.isfile(p):
                surfaces["skill"].append(p)
    return surfaces


def _mk_finding(threat: _Threat, file: str, line: Optional[int],
                span: str, surface: str) -> Dict[str, Any]:
    if threat.class_ == "secret-exposure":
        # the value is the threat: it must never be reported back
        span_out = "<REDACTED-CREDENTIAL>"
    else:
        span_out = _SPAN_REDACT_RE.sub("<REDACTED>", span)[:120]
    return {"threat_id": threat.id, "class": threat.class_,
            "severity": threat.severity, "file": file, "line": line,
            "surface": surface, "span": span_out}


def _scan_text(text: str, threats: List[_Threat], file: str,
               surface: str) -> List[Dict[str, Any]]:
    findings = []
    for threat in threats:
        for m in threat.rx.finditer(text):
            span = m.group(0)
            if threat.exempt_re and any(
                    e.search(span) for e in threat.exempt_re):
                continue
            line = text.count("\n", 0, m.start()) + 1
            findings.append(_mk_finding(threat, file, line, span, surface))
    return findings


def _scan_config_file(text: str, threats: List[_Threat], file: str,
                      surface: str) -> List[Dict[str, Any]]:
    """Raw-text scan + compact per-entry scan for json_entries threats
    (multi-line JSON is invisible to single-line regexes otherwise)."""
    findings = _scan_text(text, threats, file, surface)
    try:
        cfg = json.loads(text)
    except (ValueError, TypeError):
        return findings
    entries = []
    if isinstance(cfg, dict):
        for key in ("permissions", "services"):
            val = cfg.get(key)
            if isinstance(val, list):
                entries.extend(e for e in val if isinstance(e, dict))
    for entry in entries:
        compact = json.dumps(entry, separators=(",", ":"),
                             ensure_ascii=False)
        for threat in threats:
            if not threat.json_entries:
                continue
            for m in threat.rx.finditer(compact):
                span = m.group(0)
                if threat.exempt_re and any(
                        e.search(span) for e in threat.exempt_re):
                    continue
                findings.append(_mk_finding(threat, file, None, span, surface))
    return findings


def _split_accepted(findings: List[Dict[str, Any]],
                    accepted_entries: List[Dict[str, Any]],
                    root: str) -> Tuple[List[Dict[str, Any]],
                                       List[Dict[str, Any]]]:
    """Split findings into (active, accepted) per known_accepted (threat DB).

    Match key = (threat_id, vault-relative file path). Accepted findings
    are reviewed true positives (rationale recorded in threat_db.json):
    they are reported for auditability but never block the tier.
    """
    index: Dict[Tuple[str, str], str] = {}
    for entry in accepted_entries:
        tid = entry.get("threat_id")
        f_rel = os.path.normpath(entry.get("file", ""))
        if tid and f_rel:
            index[(tid, f_rel)] = entry.get("rationale", "")
    if not index:
        return list(findings), []
    active: List[Dict[str, Any]] = []
    accepted: List[Dict[str, Any]] = []
    for f in findings:
        try:
            f_rel = os.path.normpath(os.path.relpath(f["file"], root))
        except ValueError:
            f_rel = f["file"]
        key = (f["threat_id"], f_rel)
        if key in index:
            entry = dict(f)
            entry["accepted_rationale"] = index[key]
            accepted.append(entry)
        else:
            active.append(f)
    return active, accepted


def run_quick(threat_db_path: str = None, root: str = None,
              include_global: bool = True) -> Dict[str, Any]:
    """Runs the <60s quick tier: declared surfaces vs the threat DB."""
    t0 = time.monotonic()
    result: Dict[str, Any] = {
        "status": "error", "elapsed_ms": 0, "findings": [], "accepted": [],
        "counts": {"critical": 0, "high": 0, "medium": 0, "low": 0},
        "surfaces_scanned": 0, "errors": [],
        "threat_db": threat_db_path or THREAT_DB_DEFAULT,
    }
    root = root or VAULT_ROOT_DEFAULT
    db, errs = _load_threat_db(threat_db_path or THREAT_DB_DEFAULT)
    if db is None:
        result["errors"].extend(errs)
        result["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
        return result
    by_scope: Dict[str, List[_Threat]] = {}
    for threat in db["threats"]:
        for scope in threat.scope:
            by_scope.setdefault(scope, []).append(threat)
    for surface, paths in _discover_surfaces(root, include_global).items():
        threats = by_scope.get(surface, [])
        if not threats:
            continue
        for path in paths:
            result["surfaces_scanned"] += 1
            try:
                with open(path, "r", encoding="utf-8",
                          errors="replace") as fh:
                    text = fh.read()
            except OSError as err:
                result["errors"].append(f"{path}: unreadable: {err}")
                continue
            if surface == "config":
                result["findings"].extend(
                    _scan_config_file(text, threats, path, surface))
            else:
                result["findings"].extend(
                    _scan_text(text, threats, path, surface))
    result["findings"], result["accepted"] = _split_accepted(
        result["findings"], db.get("known_accepted", []), root)
    for f in result["findings"]:
        sev = f["severity"] if f["severity"] in result["counts"] else "low"
        result["counts"][sev] += 1
    result["threat_db_version"] = db.get("version", "?")
    result["status"] = "ok"
    result["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
    return result


def print_quick(res: Dict[str, Any]) -> None:
    print("=" * 65)
    print(" \U0001F6E1  AnD os Security Quick Tier (T5: config vs threat DB)")
    print("=" * 65)
    print(f" Threat DB       : {res['threat_db']} "
          f"(v{res.get('threat_db_version', '?')})")
    print(f" Surfaces Scanned: {res['surfaces_scanned']}")
    print(f" Elapsed         : {res['elapsed_ms']} ms")
    print(f" Findings        : {len(res['findings'])} "
          f"(critical: {res['counts']['critical']} | "
          f"high: {res['counts']['high']} | "
          f"medium: {res['counts']['medium']} | "
          f"low: {res['counts']['low']})")
    print("-" * 65)
    if res["errors"]:
        for e in res["errors"]:
            print(f" \u26A0\uFE0F {e}")
    if not res["findings"]:
        print(" No known-threat matches on the declared surfaces.")
    else:
        for f in res["findings"]:
            icon = "\U0001F534" if f["severity"] in ("critical", "high") \
                else "\U0001F7E1"
            line = f":{f['line']}" if f.get("line") else ""
            print(f" {icon} [{f['severity'].upper()}] {f['threat_id']} "
                  f"({f['class']}) {f['file']}{line}")
            print(f"     \u2514\u2013 {f['span']}")
    if res.get("accepted"):
        print("-" * 65)
        print(f" Accepted (reviewed true-positives, non-blocking): "
              f"{len(res['accepted'])}")
        for f in res["accepted"]:
            line = f":{f['line']}" if f.get("line") else ""
            print(f" \u2705 {f['threat_id']} ({f['class']}) {f['file']}{line}")
            print(f"     \u2514\u2013 accepted: {f['accepted_rationale']}")
    print("=" * 65)


def main():
    # Legacy shim: `sec_audit.py <path>` == `sec_audit.py scan <path>`
    if len(sys.argv) > 1 and sys.argv[1] not in ("scan", "quick",
                                                 "threat-db-update"):
        sys.argv.insert(1, "scan")
    parser = argparse.ArgumentParser(
        description="AnD os Security & OWASP Top-10 / Injection Scanner "
                    "(scan) + threat-DB quick tier (quick, T5)")
    sub = parser.add_subparsers(dest="command")
    p_scan = sub.add_parser(
        "scan", help="full AST/OWASP scan (legacy behavior, default)")
    p_scan.add_argument("path", nargs="?", default="and_os",
                        help="Path or directory to scan (default: and_os)")
    p_quick = sub.add_parser(
        "quick", help="threat-DB quick tier: declared surfaces vs "
                      "and_os/etc/threat_db.json (<60s budget)")
    p_quick.add_argument("--threat-db", default=None,
                         help="Alternate threat DB (default: "
                              "and_os/etc/threat_db.json)")
    p_quick.add_argument("--root", default=None,
                         help="Vault root for surface discovery "
                              "(default: the running vault)")
    p_quick.add_argument("--local-only", action="store_true",
                         help="Skip the global ~/.config/opencode config")
    p_quick.add_argument("--json", action="store_true",
                         help="Machine-readable output")
    p_upd = sub.add_parser(
        "threat-db-update",
        help="T5b: add validated threats to the known-threats DB "
             "(cadence: incident or annual; atomic write)")
    p_upd.add_argument("--specs", required=True,
                       help="Path to a JSON file: one threat spec or a "
                            "list of specs (class/name/pattern/scope/"
                            "severity/source/note)")
    p_upd.add_argument("--reason", required=True,
                       help="Cadence marker: incident id or 'annual' "
                            "(recorded in the DB update history)")
    p_upd.add_argument("--threat-db", default=None,
                       help="Alternate threat DB (default: "
                            "and_os/etc/threat_db.json)")
    p_upd.add_argument("--dry-run", action="store_true",
                       help="Validate and report the would-add ids; "
                            "write nothing")
    args = parser.parse_args()

    if args.command == "quick":
        res = run_quick(threat_db_path=args.threat_db, root=args.root,
                        include_global=not args.local_only)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print_quick(res)
        blocked = (res["status"] == "error") or \
            (res["counts"]["critical"] + res["counts"]["high"]) > 0
        sys.exit(1 if blocked else 0)
    if args.command == "threat-db-update":
        try:
            with open(args.specs, "r", encoding="utf-8") as fh:
                specs = json.load(fh)
        except (OSError, ValueError) as err:
            print(json.dumps({"status": "error",
                              "errors": [f"specs unreadable: {err}"]}))
            sys.exit(1)
        res = threat_db_update(specs,
                               args.threat_db or THREAT_DB_DEFAULT,
                               reason=args.reason,
                               dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["status"] == "ok" else 1)
    # command is None (bare invocation) or "scan" -> full scan
    path = getattr(args, "path", None) or "and_os"
    auditor = SecurityAuditor(path)
    report = auditor.run()
    print_report(report)
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
