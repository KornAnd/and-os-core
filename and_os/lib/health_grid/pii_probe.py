"""
pii_probe.py — Ring 2.12: PII Contract Coverage (W-SKILLS-PII-0712 P4, 07.12).

The zero-leak export contract (and_os/bin/export_skills.py:
FORBIDDEN_LEAK_PATTERNS + sanitize_file_content + audit_leaks) is the
mechanism that keeps personal data out of public skill exports. The
04.12 PII audit (Nero/reports/SKILLS_PII_AUDIT_2026-12-04.md, finding F1)
showed the failure mode: personal tokens present in exportable skills
but absent from the contract (NDA codenames) would have shipped verbatim.

This probe turns that discipline into a machine invariant. Semantics —
an exact mirror of the export pipeline order (export_skills.py Step 3):
for every file of every exportable skill (STANDALONE_SKILLS),
sanitize_file_content() is applied first, then audit_leaks() must yield
zero leaks. A hit means personal data the contract does NOT cover
(F1-class gap) — RED, blocking.

Public storefront overlays (the `public/` subdir convention of
PUBLICATION_OVERRIDES) are exempt: synthetic by design, covered by the
export gate + the S1 zero-leak canaries at publish time.

Coverage boundary (honest scope): the probe mirrors the contract's own
visibility — it catches tokens the pattern set detects but the
sanitizer misses (the F1-class gap) and, by design, secrets that no
sanitizer may generalize. Brand-new PII classes absent from every
pattern (e.g. a new surname) are invisible to any pattern gate; they
are controlled by the Data Contract blocks (P3, values stay in the Red
Zone) and by periodic manual PII audits — not by this probe.

Fail-closed: if the export contract cannot be loaded, the probe reports
a hard failure (a silent green would mask every leak).

Layering note: lib/ must not import the and_os.bin package (no
precedent); the contract module is loaded from its file path via
importlib — the same mechanism the test suite uses
(test_export_leak_self_reference._load_bin_module).
"""

import importlib.util
import os

if __package__ in (None, ""):
    # direct execution: make the vault root importable before the package
    # import below (mirrors the other health_grid probes).
    import sys as _sys
    _sys.path.insert(0, os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))

from and_os.lib.health_grid import BaseProbeResult

CONTRACT_REL = os.path.join("and_os", "bin", "export_skills.py")
SKILLS_REL = os.path.join("and_os", "lib", "skills")
SCAN_SUFFIXES = (".md", ".py", ".json")
EXCLUDED_DIRS = {"__pycache__", "node_modules", ".venv", "audits"}


def _host_vault_root():
    # and_os/lib/health_grid/ -> vault root (3 levels up)
    return os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))


def _load_contract(contract_root):
    """Load the export contract module from its file path.

    Raises OSError when the contract file is missing — the probe's
    fail-closed condition (never a silent green).
    """
    path = os.path.join(contract_root, CONTRACT_REL)
    if not os.path.isfile(path):
        raise OSError("export contract not found: %s" % os.path.join(
            contract_root, CONTRACT_REL))
    spec = importlib.util.spec_from_file_location(
        "pii_probe_export_contract", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _line_of(content, start):
    return content.count("\n", 0, start) + 1


def scan(vault_root, skills=None, contract_root=None):
    """Scan exportable skills for contract-uncovered personal data.

    Returns (leaks, scanned_files).
    leaks: [{"file", "line", "pattern", "match"}] sorted by file/line.

    vault_root:    tree holding the skills directories to scan.
    skills:        skill names to scan (default: the contract's
                   STANDALONE_SKILLS — the live export list, one SSoT).
    contract_root: tree holding and_os/bin/export_skills.py (default:
                   the probe's own vault).
    """
    contract = _load_contract(contract_root or vault_root)
    skill_names = list(skills) if skills is not None else list(
        contract.STANDALONE_SKILLS)
    skills_base = os.path.join(vault_root, SKILLS_REL)
    leaks = []
    scanned = 0
    for skill in skill_names:
        skill_dir = os.path.join(skills_base, skill)
        if not os.path.isdir(skill_dir):
            continue
        for root, dirs, files in os.walk(skill_dir):
            # public storefront overlay: synthetic by design, covered by
            # the export gate + S1 canaries — exempt from this probe.
            dirs[:] = sorted(
                d for d in dirs if d not in EXCLUDED_DIRS and d != "public")
            for name in sorted(files):
                if not name.endswith(SCAN_SUFFIXES):
                    continue
                full = os.path.join(root, name)
                rel = os.path.relpath(full, vault_root)
                scanned += 1
                try:
                    with open(full, "r", encoding="utf-8") as fh:
                        content = fh.read()
                except (OSError, UnicodeDecodeError):
                    continue
                # exact pipeline order: sanitize first, then audit.
                clean = contract.sanitize_file_content(content)
                file_leaks, _self_refs = contract.audit_leaks(
                    clean, contract.FORBIDDEN_LEAK_PATTERNS)
                if not file_leaks:
                    continue
                # line attribution: consume occurrences in order
                cursor = 0
                for pattern, matched in file_leaks:
                    idx = clean.find(matched, cursor)
                    if idx == -1:
                        idx = clean.find(matched)
                    else:
                        cursor = idx + len(matched)
                    leaks.append({
                        "file": rel,
                        "line": _line_of(clean, idx),
                        "pattern": pattern,
                        "match": matched,
                    })
    leaks.sort(key=lambda item: (item["file"], item["line"], item["match"]))
    return leaks, scanned


class PiiProbe:
    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True,
            contract_root: str = None) -> BaseProbeResult:
        result = BaseProbeResult(
            name="Ring 2.12: PII Contract Coverage (exportable skills)",
            ring=2)
        try:
            leaks, scanned = scan(vault_root, contract_root=contract_root)
        except (OSError, ValueError) as err:
            # fail-closed: an unreadable contract masks every leak
            result.errors.append(
                "pii probe unmeasured — export contract unavailable: %s" % err)
            result.issues_count = 1
            result.passed = False
            if verbose:
                print("  • PII Contract Coverage: FAILED CLOSED (%s)" % err)
            return result
        result.details = {
            "files_scanned": scanned,
            "uncovered_leaks": len(leaks),
            "contract": CONTRACT_REL,
            "registry": "and_os/etc/red_zone_ssot.json",
        }
        for item in leaks[:10]:
            result.errors.append(
                "uncovered PII in exportable skill: %s:%d pattern %r "
                "match %r — extend the export contract (%s) or "
                "externalize the value to the Red Zone" % (
                    item["file"], item["line"], item["pattern"],
                    item["match"], CONTRACT_REL))
        if len(leaks) > 10:
            result.errors.append(
                "... and %d more uncovered PII site(s)" % (len(leaks) - 10))
        result.issues_count = len(leaks)
        result.passed = not leaks
        if verbose:
            print("  • PII Contract Coverage: %d uncovered leak(s) in %d files"
                  % (len(leaks), scanned))
        return result


if __name__ == "__main__":
    import json as _json
    import sys as _sys

    vroot = _host_vault_root()
    try:
        found, n_files = scan(vroot)
        print(_json.dumps({"files_scanned": n_files, "uncovered_leaks": len(found),
                           "leaks": found[:25]}, ensure_ascii=False, indent=2))
        _sys.exit(1 if found else 0)
    except OSError as err:
        print("FAIL-CLOSED: %s" % err, file=_sys.stderr)
        _sys.exit(2)
