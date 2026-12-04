#!/usr/bin/env python3
"""
gate_integrity_probe.py — Gate Integrity Probe for AnD os.

Detects WEAKENED QUALITY GATES: checks that silently stop failing.
Complements (does not duplicate) check_code_hygiene.py — the clean-code
guard owns code style across all files; this probe owns the integrity
of the verification gates themselves (tests, suppressions, timing):

  G1. Unjustified skips:    @pytest.mark.skip / xfail / pytest.skip()
                            without a reason argument.
  G2. Unspecific suppressions:  # noqa or # type: ignore without a
                            rule code (bare suppressions hide regressions).
  G3. Assertion-free tests: test functions containing no assert,
                            no raise, and no pytest.raises/fixture check.
  G4. Inflated timing:      time.sleep(N>5) or timeout=N>300 inside
                            test files (gates stretched past their budget).
  G5. Swallowed test failures: try/except Exception: pass inside a
                            test function (a gate that cannot fail).

Scan scope: Python files under the given roots (default: and_os/bin,
and_os/lib, and_os/tests), excluding .venv and vault_shadow.

Annotation registry (26.11 audit F6): findings manually verified as
justified (e.g. self.fail()-based assertions invisible to the static G3
scan, sleeps inside spawned-child command payloads flagged by the
line-based G4 scan) are suppressed DECLARATIVELY via
and_os/etc/gate_integrity_annotations.json. The key is (class, file,
detail) — line-number-independent. Suppression is transparent (annotated
findings are printed with their reason), and the registry is
bidirectional: a stale annotation (matching no live finding) is a
failure, so it cannot accumulate permanent blind spots (f5 pattern).
An invalid registry is a usage error, never a silent no-annotations
fallback.

Usage:
  python3 gate_integrity_probe.py [--annotations PATH] [root ...]

Exit codes: 0 clean (0 active findings, no stale annotations) ·
            1 active findings or stale annotations · 2 usage/environment.
Read-only, no network, standard library only.
"""

import ast
import json
import os
import re
import sys
from typing import Iterator

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2

NOQA_BARE_RE = re.compile(r"#\s*noqa\s*$")
NOQA_CODED_RE = re.compile(r"#\s*noqa\s*(:|\[| )\s*[A-Z]")
TYPE_IGNORE_BARE_RE = re.compile(r"#\s*type:\s*ignore\s*$")
TYPE_IGNORE_CODED_RE = re.compile(r"#\s*type:\s*ignore\s*\[")
SLEEP_RE = re.compile(r"time\.sleep\(\s*(\d+(?:\.\d+)?)\s*\)")
TIMEOUT_RE = re.compile(r"timeout\s*=\s*(\d+(?:\.\d+)?)\s*[,)\n]")

SLEEP_BUDGET_SECONDS = 5.0
TIMEOUT_BUDGET_SECONDS = 300.0

EXCLUDED_DIRS = {".venv", "vault_shadow", "__pycache__", ".git"}

# 26.11 audit F6: the declarative annotation registry (Rule #52 - the
# suppression is data, not code). Key = (class, file, detail, line) where
# detail is the probe's own static text and line is OPTIONAL: omitted =
# matches any line with that detail (line-number-independent, so plain
# annotations survive reformatting); present = exact line (needed when
# the same detail repeats in one file, e.g. four 60s child-payload
# sleeps in one test module).
DEFAULT_ANNOTATIONS_PATH = os.path.join("and_os", "etc",
                                        "gate_integrity_annotations.json")
REQUIRED_ENTRY_FIELDS = ("class", "file", "detail", "reason",
                         "approved", "approved_by")
GATE_CLASSES = ("G1", "G2", "G3", "G4", "G5")


class AnnotationRegistryError(ValueError):
    """The annotation registry exists but is invalid (fail-loud)."""


def fail_usage(message: str) -> None:
    sys.stderr.write(f"[gate_integrity_probe] ERROR: {message}\n")
    sys.exit(EXIT_USAGE)


def load_annotations(path: str) -> dict:
    """Read the registry -> {(cls, file, detail): {line|None: entry}}.

    Absent path or file = no annotations (backward compatible). A
    present but invalid registry raises AnnotationRegistryError -
    never a silent no-annotations fallback.
    """
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, json.JSONDecodeError) as err:
        raise AnnotationRegistryError(f"cannot parse {path}: {err}") from err
    if not isinstance(doc, dict):
        raise AnnotationRegistryError(
            f"{path}: top level must be a JSON object")
    entries = doc.get("annotations")
    if not isinstance(entries, list):
        raise AnnotationRegistryError(
            f"{path}: 'annotations' must be a list")
    index = {}
    for number, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise AnnotationRegistryError(
                f"{path}: annotation #{number} must be an object")
        missing = [field for field in REQUIRED_ENTRY_FIELDS
                   if field not in entry]
        if missing:
            raise AnnotationRegistryError(
                f"{path}: annotation #{number} missing {missing}")
        if entry["class"] not in GATE_CLASSES:
            raise AnnotationRegistryError(
                f"{path}: annotation #{number} has unknown class "
                f"{entry['class']!r}")
        line = entry.get("line")
        if line is not None and (not isinstance(line, int) or line < 1):
            raise AnnotationRegistryError(
                f"{path}: annotation #{number} has an invalid 'line'")
        base = (str(entry["class"]), os.path.normpath(str(entry["file"])),
                str(entry["detail"]))
        slot = index.setdefault(base, {})
        if line in slot:
            raise AnnotationRegistryError(
                f"{path}: duplicate annotation for {base} line={line}")
        slot[line] = entry
    return index


def split_findings(findings: list, annotations: dict):
    """(active, annotated, stale) - suppression is data, not silence.

    active:    findings not covered by the registry (the signal).
    annotated: (path, line, cls, detail, entry) - printed with reasons.
    stale:     ((cls, file, detail), line, entry) - registry entries
               matching no live finding (registry drift: the
               bidirectional half, f5 pattern).

    Match rule: a lineless annotation covers ANY line with its detail
    (first match wins); a line-refined annotation covers its exact line
    only.
    """
    active = []
    annotated = []
    matched = set()
    for finding in findings:
        path, line, code, detail = finding
        base = (code, os.path.normpath(path), detail)
        slot = annotations.get(base)
        entry = None
        if slot:
            if None in slot:
                entry = slot[None]
                matched.add((base, None))
            elif line in slot:
                entry = slot[line]
                matched.add((base, line))
        if entry is None:
            active.append(finding)
        else:
            annotated.append((path, line, code, detail, entry))
    stale = [((base, ann_line), entry)
             for base, slot in annotations.items()
             for ann_line, entry in slot.items()
             if (base, ann_line) not in matched]
    return active, annotated, stale


def iter_python_files(roots: list) -> Iterator[str]:
    """Yields Python files under the roots (exclusions applied)."""
    for root in roots:
        if not os.path.isdir(root):
            fail_usage(f"scan root is not a directory: {root}")
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS]
            for name in filenames:
                if name.endswith(".py"):
                    yield os.path.join(dirpath, name)


def is_test_file(path: str) -> bool:
    return "/tests/" in path or path.startswith("tests/") \
        or os.path.basename(path).startswith("test_")


def scan_suppressions(path: str, lines: list, findings: list) -> None:
    """G2: bare # noqa / # type: ignore without a rule code."""
    for index, line in enumerate(lines, start=1):
        if NOQA_BARE_RE.search(line) and not NOQA_CODED_RE.search(line):
            findings.append((path, index, "G2", "bare # noqa (no rule code)"))
        if TYPE_IGNORE_BARE_RE.search(line) and \
                not TYPE_IGNORE_CODED_RE.search(line):
            findings.append(
                (path, index, "G2", "bare # type: ignore (no code)"))


def scan_timing(path: str, lines: list, findings: list) -> None:
    """G4: sleep/timeout beyond budget inside test files."""
    if not is_test_file(path):
        return
    for index, line in enumerate(lines, start=1):
        for match in SLEEP_RE.finditer(line):
            value = float(match.group(1))
            if value > SLEEP_BUDGET_SECONDS:
                findings.append(
                    (path, index, "G4",
                     f"time.sleep({value}) > {SLEEP_BUDGET_SECONDS}s budget"))
        for match in TIMEOUT_RE.finditer(line):
            value = float(match.group(1))
            if value > TIMEOUT_BUDGET_SECONDS:
                findings.append(
                    (path, index, "G4",
                     f"timeout={value}s > {TIMEOUT_BUDGET_SECONDS}s budget"))


def has_assertion(node: ast.AST) -> bool:
    """True when a test body asserts, raises, or uses a check fixture.

    Recognizes both harness styles: pytest (assert statements,
    pytest.raises) and unittest (self.assert* method calls).
    """
    for child in ast.walk(node):
        if isinstance(child, ast.Assert):
            return True
        if isinstance(child, ast.Raise):
            return True
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Attribute):
                if func.attr in ("raises", "warns", "deprecated_call"):
                    return True
                if func.attr.startswith("assert"):
                    return True
            if isinstance(func, ast.Name) and func.id in (
                    "assert_raises", "assertWarns", "check"):
                return True
    return False


def scan_ast(path: str, tree: ast.AST, findings: list) -> None:
    """G1 (skip/xfail), G3 (assertion-free), G5 (swallowed failures)."""
    is_test = is_test_file(path)
    for node in ast.walk(tree):
        # G1: skip/xfail decorators and calls without a reason.
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for deco in node.decorator_list:
                args = []
                keywords = []
                if isinstance(deco, ast.Call):
                    name = ast.unparse(deco.func)
                    args, keywords = deco.args, deco.keywords
                elif isinstance(deco, ast.Attribute):
                    name = ast.unparse(deco)
                else:
                    continue
                if not name.endswith(("mark.skip", "mark.xfail",
                                      "mark.skipif")):
                    continue
                has_reason = any(
                    isinstance(kw, ast.keyword)
                    and kw.arg in ("reason", "condition")
                    for kw in keywords)
                if name.endswith("mark.skipif"):
                    has_reason = len(args) >= 2 or has_reason
                if not has_reason:
                    findings.append(
                        (path, node.lineno, "G1",
                         f"{name} without reason in "
                         f"{node.name}()"))
        # G3: assertion-free test functions.
        if (is_test and isinstance(node, (ast.FunctionDef,
                                          ast.AsyncFunctionDef))
                and node.name.startswith("test_")
                and not has_assertion(node)):
            findings.append(
                (path, node.lineno, "G3",
                 f"assertion-free test: {node.name}()"))
        # G5: try/except Exception: pass inside test functions.
        if is_test and isinstance(node, ast.Try):
            for handler in node.handlers:
                if handler.type is None or (
                        isinstance(handler.type, ast.Name)
                        and handler.type.id in ("Exception", "BaseException")):
                    if any(isinstance(st, ast.Pass)
                           for st in handler.body):
                        findings.append(
                            (path, node.lineno, "G5",
                             "except Exception/...: pass inside test "
                             "(gate cannot fail)"))


def print_findings(active: list, annotated: list = None, stale: list = None) -> None:
    annotated = annotated or []
    stale = stale or []
    sys.stdout.write("\n" + "=" * 68 + "\n")
    sys.stdout.write("🛡️  Gate Integrity Probe (system-audit v1.1)\n")
    sys.stdout.write("=" * 68 + "\n")
    if not active and not annotated and not stale:
        sys.stdout.write("clean: no weakened gates detected\n")
        sys.stdout.write("=" * 68 + "\n")
        return
    by_class = {}
    for path, line, code, detail in active:
        by_class.setdefault(code, []).append((path, line, detail))
    for code in sorted(by_class):
        items = by_class[code]
        sys.stdout.write(f"\n{code}: {len(items)} finding(s)\n")
        for path, line, detail in items[:30]:
            sys.stdout.write(f"   {path}:{line}  {detail}\n")
        if len(items) > 30:
            sys.stdout.write(f"   ... and {len(items) - 30} more\n")
    if active:
        sys.stdout.write(f"\nSUMMARY: {len(active)} active weakened-gate "
                         f"finding(s) across {len(by_class)} class(es)\n")
    if annotated:
        sys.stdout.write(f"\nANNOTATED (manually verified, suppressed "
                         f"with reasons) - {len(annotated)}\n")
        for path, line, code, detail, entry in annotated:
            sys.stdout.write(f"   {path}:{line}  {detail}\n")
            sys.stdout.write(f"      ↳ {entry['reason']}\n"
                             f"        (approved {entry['approved']}, "
                             f"{entry['approved_by']})\n")
    if stale:
        sys.stdout.write(f"\nSTALE ANNOTATIONS (registry drift - clean "
                         f"up) - {len(stale)}\n")
        for (base, ann_line), entry in stale:
            code, path, detail = base
            where = f":{ann_line}" if ann_line is not None else ""
            sys.stdout.write(f"   [{code}] {path}{where}: {detail} "
                             f"(approved {entry['approved']})\n")
    sys.stdout.write("=" * 68 + "\n")


def collect_findings(roots: list) -> list:
    """Scan the roots and return the sorted raw findings."""
    findings = []
    for path in iter_python_files(roots):
        try:
            with open(path, "r", encoding="utf-8",
                      errors="replace") as handle:
                lines = handle.read().splitlines()
        except OSError as err:
            fail_usage(f"cannot read {path}: {err}")
        scan_suppressions(path, lines, findings)
        scan_timing(path, lines, findings)
        try:
            tree = ast.parse("\n".join(lines), filename=path)
        except SyntaxError as err:
            fail_usage(f"syntax error in {path}:{err.lineno} "
                       f"(fix syntax before gate probing)")
        scan_ast(path, tree, findings)
    findings.sort(key=lambda item: (item[0], item[1]))
    return findings


def run_probe(roots: list, annotations_path: str = None):
    """Scan + split into (active, annotated, stale).

    annotations_path=None resolves to DEFAULT_ANNOTATIONS_PATH (the
    declarative registry next to the probe's SSoT config dir); a
    non-existent registry file is the no-annotations backward-compat
    case, a malformed one raises AnnotationRegistryError.
    """
    findings = collect_findings(roots)
    annotations = load_annotations(
        annotations_path if annotations_path
        else DEFAULT_ANNOTATIONS_PATH)
    return split_findings(findings, annotations)


def parse_argv(argv: list):
    """(roots, annotations_path): --annotations PATH, the rest is roots."""
    annotations_path = None
    roots = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--annotations":
            if index + 1 >= len(argv):
                fail_usage("--annotations requires a path")
            annotations_path = argv[index + 1]
            index += 2
        else:
            roots.append(arg)
            index += 1
    return roots, annotations_path


def main(argv: list) -> int:
    roots, annotations_path = parse_argv(argv)
    if not roots:
        roots = ["and_os/bin", "and_os/lib", "and_os/tests"]
    try:
        active, annotated, stale = run_probe(roots, annotations_path)
    except AnnotationRegistryError as err:
        fail_usage(f"annotation registry: {err}")
    print_findings(active, annotated, stale)
    if active or stale:
        return EXIT_FINDINGS
    return EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
