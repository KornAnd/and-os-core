#!/usr/bin/env python3
"""
release_pipeline.py — Canonical Release Pipeline (audit R3, F3; R3-VER-1..3).

`sys_cli release bump` delegates to this module. The sequence is strict:
  1. Optional quality gate (quick_verify + Health Grid audit) — read-only
     precondition; a blocking failure aborts the release before ANY state
     change, so no orphan checkpoints are left behind (R3-VER-3).
  2. Pre-release CoW checkpoint (safety net for the transition, R3-VER-2).
  3. Canonical write: and_os/etc/system.json — the SSoT file is the single
     manual write of the whole pipeline.
  4. Root projection: manifest_projector.project_root() — regenerates the
     thin root system.json with a fresh canonical_sha256. The legacy bump
     hand-wrote BOTH files, leaving the hash chain stale (Ring 3 RED until a
     manual re-projection — R3-VER-1).
  5. Ledger: release_ledger.record_release() — SQLite + CHANGELOG.md +
     RELEASE_LEDGER.json + rules fast index (via sync_projections).
  5.5. Document/config version projections (audit 28.11, F1): the
     SYSTEM.md header marker, toolchain.lock.json (Rule #68), the
     SECURITY export-template matrix. A failure aborts loudly, the
     same as a broken integrity verify (no silent green release).
  5.6. Code version parity sync (1.9.0 release learnings): banner
     literals in and_os/**.py, the four hardcoded fallback sites,
     obsidian_blueprint.json, the context docs (AGENTS.md beacon,
     and_os/CONTEXT.md). The manifest chain does not touch the CODE
     version surface; without this step the version gates go red right
     after a successful release.
  5.7. Security baseline release-time handling (Rule #70): version-text
     artifacts are re-frozen automatically; a GENUINE new finding aborts
     the release loudly — new risk is never absorbed silently.
  6. Post-release integrity verify — a failure is reported loudly
     (ok=False, exit 1 upstream), never as a silent green release.
  7. Full-suite verification (T12 item 5, 13.12): the canonical
     and_os/bin/run_tests.py must be green — a release is the ultimate
     and_os mutation and subset runs are not closeout evidence.

Kernel immutability (I-1): release_ledger, manifest_projector and
checkpoint_manager are composed as-is and are never modified here.
"""

import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, "..", ".."))
BIN_DIR = os.path.join(VAULT_ROOT, "and_os", "bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import manifest_projector  # noqa: E402  (bin/ script, path-extended above)


class ReleaseAbortError(Exception):
    """The quality gate failed: the release is aborted, nothing is written."""


def default_checkpoint(vault_root: str, name: str) -> bool:
    """Creates a CoW checkpoint via the real checkpoint_manager (I-1)."""
    from checkpoint_manager import CheckpointManager
    manager = CheckpointManager(vault_root=vault_root)
    return bool(manager.create(name))


def default_quality_gate(vault_root: str) -> Tuple[bool, str]:
    """Runs the two mandatory health gates (quick_verify + Health Grid audit)."""
    py = sys.executable
    quick = subprocess.run(
        [py, os.path.join(BIN_DIR, "quick_verify.py")],
        capture_output=True, text=True, cwd=vault_root, timeout=600,
    )
    if quick.returncode != 0:
        return False, f"quick_verify failed (exit {quick.returncode})"
    audit = subprocess.run(
        [py, os.path.join(BIN_DIR, "sys_cli.py"), "audit"],
        capture_output=True, text=True, cwd=vault_root, timeout=600,
    )
    if audit.returncode != 0:
        tail = (audit.stdout or "").strip().splitlines()[-5:]
        return False, "audit failed: " + " | ".join(tail)
    return True, "quick_verify + audit PASS"


def _default_recorder(spec: Dict[str, Any]) -> None:
    from and_os.lib.core.release_ledger import record_release
    record_release(
        version=spec["version"],
        summary=spec["summary"],
        changes=spec["changes"],
        release_type=spec["release_type"],
        affected_components=spec["components"],
    )


def _read_lines(path: str) -> List[str]:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read().splitlines()


def _preserve_mode_on_replace(orig_path: str, tmp_path: str) -> None:
    """MODE PRESERVATION (13.12 v1.10.0 release): the tmp+replace atomic
    idiom creates the tmp file with the process umask (644) — rewriting an
    EXECUTABLE file silently stripped its +x bit (the v1.10.0 parity run
    hit 15 files, sys_cli.py and sbin/and_supervisor.py included). Copy
    the original's mode onto the tmp before the replace; a missing
    original (fresh file) keeps the default."""
    try:
        mode = os.stat(orig_path).st_mode
    except OSError:
        return
    try:
        os.chmod(tmp_path, stat.S_IMODE(mode))
    except OSError as err:
        # NOT silent (the silent-except budget caught the pass-only first
        # draft — correctly): a failed mode preservation would silently
        # strip +x, reopening the exact bug this helper fixes. Surface it
        # (house best-effort-with-observability pattern; the write still
        # completes, but the operator SEES the mode gap).
        sys.stderr.write(
            f"[release_pipeline] WARNING: mode preservation failed for "
            f"{tmp_path}: {err}\n")


def _write_lines_atomic(path: str, lines: List[str]) -> None:
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
        handle.write("\n")
    _preserve_mode_on_replace(path, tmp_path)
    os.replace(tmp_path, path)


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    _preserve_mode_on_replace(path, tmp_path)
    os.replace(tmp_path, path)


def sync_version_projections(vault_root: str, version: str) -> Tuple[bool, List[str]]:
    """Step 5.5 — sync the document/config version projections (audit 28.11, F1).

    The v1.6.0 bump flipped Ring 3 (manifest) to WARN because the
    pipeline covered etc/system.json + root projection + ledger, but NOT
    the three projection points the audited system promises:

      1. SYSTEM.md header marker: "AnD os v<maj.min>" on the first
         "# SYSTEM" line (the manifest_probe contract).
      2. and_os/etc/toolchain.lock.json: the "system" field (Rule #68)
         + updated_at.
      3. and_os/etc/export_template/SECURITY.md: the supported-version
         row "| <maj.min>.x | :white_check_mark: |" (newest first,
         directly under the table separator; idempotent).

    A missing or unparseable projection point is a LOUD failure
    (ok=False + an explicit error) — a release never leaves a stale
    public promise silently. This function never raises.
    """
    errors: List[str] = []
    maj_min = ".".join(version.split(".")[:2])

    # 1. SYSTEM.md header marker.
    sys_md = os.path.join(vault_root, "SYSTEM.md")
    if not os.path.exists(sys_md):
        errors.append(f"SYSTEM.md not found — the version-marker projection "
                      f"is impossible: {sys_md}")
    else:
        lines = _read_lines(sys_md)
        header_idx = next(
            (i for i, line in enumerate(lines) if line.startswith("# SYSTEM")),
            None)
        if header_idx is None:
            errors.append("SYSTEM.md: no '# SYSTEM' header line — the "
                          "version-marker projection is impossible")
        elif not re.search(r"AnD os v\d+\.\d+(?:\.\d+)?", lines[header_idx]):
            errors.append("SYSTEM.md header: no 'AnD os v<maj.min>' marker — "
                          "refusing to fabricate one into an unknown header")
        else:
            new_header = re.sub(
                r"AnD os v\d+\.\d+(?:\.\d+)?", f"AnD os v{maj_min}",
                lines[header_idx], count=1)
            if new_header != lines[header_idx]:
                lines[header_idx] = new_header
                _write_lines_atomic(sys_md, lines)

    # 2. toolchain.lock.json (Rule #68).
    lock_path = os.path.join(vault_root, "and_os", "etc", "toolchain.lock.json")
    if not os.path.exists(lock_path):
        errors.append(f"toolchain.lock.json not found — the Rule #68 "
                      f"projection is impossible: {lock_path}")
    else:
        try:
            with open(lock_path, "r", encoding="utf-8") as handle:
                lock = json.load(handle)
            lock["system"] = f"AnD os v{version}"
            lock["updated_at"] = datetime.now().astimezone().isoformat(
                timespec="seconds")
            _atomic_write_json(lock_path, lock)
        except (OSError, ValueError) as err:
            errors.append(f"toolchain.lock.json: unparseable or unwritable "
                          f"({err})")

    # 3. SECURITY.md supported-versions matrix row.
    sec_path = os.path.join(vault_root, "and_os", "etc", "export_template",
                            "SECURITY.md")
    if not os.path.exists(sec_path):
        errors.append(f"export_template/SECURITY.md not found — the "
                      f"supported-versions projection is impossible: {sec_path}")
    else:
        lines = _read_lines(sec_path)
        sep_idx = next(
            (i for i, line in enumerate(lines)
             if line.strip().startswith("| ---")),
            None)
        if sep_idx is None:
            errors.append("export_template/SECURITY.md: no version-table "
                          "separator row — the matrix projection is impossible")
        elif not any(re.match(rf"^\|\s*{re.escape(maj_min)}\.x\b", line)
                     for line in lines):
            # Match the existing first-column width (header " Version " = 9).
            cell_width = 9
            for line in lines:
                m = re.match(r"^\|\s*Version\s*\|", line)
                if m:
                    cell_width = len(line.split("|")[1])
                    break
            token = f"{maj_min}.x"
            row = f"| {token.ljust(cell_width - 1)} | :white_check_mark: |"
            lines.insert(sep_idx + 1, row)
            _write_lines_atomic(sec_path, lines)

    return (len(errors) == 0, errors)


# ---------------------------------------------------------------------------
# Step 5.6 — code version parity sync (1.9.0 release learnings)
# ---------------------------------------------------------------------------

# Hardcoded system-version fallback sites — deliberately explicit: a blind
# repo-wide literal replace could hit a dependency pin that coincidentally
# carries the same version string. The version gates (kernel_versioning_
# release_r4, test_version_literals_gate) are the backstop that catches NEW
# fallback sites; this list is the sync surface.
_FALLBACK_LITERAL_FILES = (
    os.path.join("and_os", "lib", "core", "root_config.py"),
    os.path.join("and_os", "boot", "boot_engine.py"),
    os.path.join("and_os", "bin", "sys_cli.py"),
    os.path.join("and_os", "bin", "validate_system.py"),
)
# Current-version references in the context docs (the AGENTS.md domain-
# beacon line and the and_os/CONTEXT.md header carry CURRENT version only;
# history lives in CHANGELOG.md / the release ledger, never here).
_CONTEXT_DOC_FILES = (
    "AGENTS.md",
    os.path.join("and_os", "CONTEXT.md"),
)
_SKIP_DIR_NAMES = {".venv", "venv", "__pycache__", ".git", "node_modules",
                   ".space",
                   # tests/ exclusion (13.12 v1.10.0 release): test fixtures
                   # carry SYNTHETIC version literals by design; rewriting
                   # them breaks test self-consistency (the v1.10.0 parity
                   # run rewrote test_release_pipeline.py's own assertion
                   # literals). Test files are not a version surface — the
                   # banner gate checks headers only, so no gate regresses.
                   "tests"}


def _atomic_write_text(path: str, text: str) -> None:
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        handle.write(text)
    _preserve_mode_on_replace(path, tmp_path)
    os.replace(tmp_path, path)


def sync_code_version_parity(vault_root: str, old_version: str,
                             new_version: str) -> Tuple[bool, List[str], int]:
    """Step 5.6 — sync the CODE version surface old_version -> new_version.

    Four surfaces the version gates enforce but the manifest chain (steps
    3-5.5) does not touch:

      1. Banner literals "AnD os v<old>" in every .py under and_os/ (the
         banner-parity gate derives canonical from system.json).
      2. Hardcoded fallback literals in the four known fallback files
         ("old" / "vold" -> "new" / "vnew").
      3. and_os/etc/obsidian_blueprint.json "version" field.
      4. Context docs (AGENTS.md beacon, and_os/CONTEXT.md header) — any
         "AnD os v<maj.min.patch>" reference (current-version only by
         convention; history lives in the ledger).

    Missing targets are SKIPPED (logged, not errors): the version gates
    and the full suite are the anomaly backstop. Idempotent: already-
    synced surfaces are left byte-identical. Never raises.
    """
    errors: List[str] = []
    changed = 0
    old_banner = f"AnD os v{old_version}"
    new_banner = f"AnD os v{new_version}"

    # 1. Banner literals in .py files.
    and_root = os.path.join(vault_root, "and_os")
    if os.path.isdir(and_root):
        for broot, bdirs, bfiles in os.walk(and_root):
            bdirs[:] = [d for d in bdirs if d not in _SKIP_DIR_NAMES]
            for bf in bfiles:
                if not bf.endswith(".py"):
                    continue
                path = os.path.join(broot, bf)
                try:
                    with open(path, "r", encoding="utf-8",
                              errors="replace") as handle:
                        src = handle.read()
                except OSError as err:
                    errors.append(f"code-parity: unreadable {path}: {err}")
                    continue
                if old_banner not in src:
                    continue
                _atomic_write_text(path, src.replace(old_banner, new_banner))
                changed += 1
    else:
        errors.append(f"code-parity: and_os/ not found under {vault_root}")

    # 2. Fallback literals (explicit file list — see _FALLBACK_LITERAL_FILES).
    for rel in _FALLBACK_LITERAL_FILES:
        path = os.path.join(vault_root, *rel.split(os.sep))
        if not os.path.exists(path):
            continue  # skip; the version gates are the backstop
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                src = handle.read()
        except OSError as err:
            errors.append(f"code-parity: unreadable {path}: {err}")
            continue
        new_src = src.replace(f'"{old_version}"', f'"{new_version}"')
        new_src = new_src.replace(f'"v{old_version}"', f'"v{new_version}"')
        if new_src != src:
            _atomic_write_text(path, new_src)
            changed += 1

    # 3. Blueprint version field (text-level: the file's structure is
    #    projection-generated; a targeted field replace is the safe edit).
    bp_path = os.path.join(vault_root, "and_os", "etc",
                           "obsidian_blueprint.json")
    if os.path.exists(bp_path):
        try:
            with open(bp_path, "r", encoding="utf-8", errors="replace") as handle:
                src = handle.read()
        except OSError as err:
            errors.append(f"code-parity: unreadable {bp_path}: {err}")
            src = None
        if src is not None:
            new_src = src.replace(f'"version": "{old_version}"',
                                  f'"version": "{new_version}"')
            if new_src != src:
                _atomic_write_text(bp_path, new_src)
                changed += 1

    # 4. Context docs — current-version references.
    ctx_re = re.compile(r"AnD os v\d+\.\d+(?:\.\d+)?")
    for rel in _CONTEXT_DOC_FILES:
        path = os.path.join(vault_root, *rel.split(os.sep))
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                src = handle.read()
        except OSError as err:
            errors.append(f"code-parity: unreadable {path}: {err}")
            continue
        new_src, n = ctx_re.subn(f"AnD os v{new_version}", src)
        if new_src != src:  # subn counts matches even when text is identical
            _atomic_write_text(path, new_src)
            changed += 1

    return (len(errors) == 0, errors, changed)


# ---------------------------------------------------------------------------
# Step 5.7 — security baseline release-time handling (Rule #70)
# ---------------------------------------------------------------------------

_SECURITY_CHECKER_REL = os.path.join(
    "and_os", "lib", "skills", "system-audit", "scripts",
    "security_baseline_check.py")
_FINDING_LINE_RE = re.compile(r"^\s+(\S+):(\d+)\s+\[([A-Z0-9-]+)\]\s+(.*)$")
_VERSION_NUM_RE = re.compile(r"\d+\.\d+(?:\.\d+)?")


def _normalize_version_text(text: str) -> str:
    return _VERSION_NUM_RE.sub("<VER>", str(text))


def classify_baseline_findings(checker_output: str) -> Tuple[List[Dict], List[Dict]]:
    """Split the checker's NEW findings into version artifacts and genuine.

    A VERSION ARTIFACT: a NEW finding whose (file, class, version-
    normalized snippet) has a RESOLVED counterpart — i.e. the same finding
    whose snippet changed only by version digits (a banner line bumped
    with the release). Anything else is GENUINE new risk: the release must
    abort loudly, never absorb it into the baseline silently.
    Returns (artifacts, genuine) — lists of {"file", "klass", "snippet"}.
    """
    text = str(checker_output or "")
    new_m = re.search(r"NEW \(release blockers\):\s*\d+\n(.*?)(?=\nRESOLVED|\nVERDICT|\Z)",
                      text, re.S)
    resolved_m = re.search(r"RESOLVED \(informational\):\s*\d+\n(.*?)(?=\nVERDICT|\Z)",
                           text, re.S)

    def _parse(block: str) -> List[Dict]:
        out = []
        for line in (block or "").splitlines():
            m = _FINDING_LINE_RE.match(line)
            if m:
                out.append({"file": m.group(1), "klass": m.group(3),
                            "snippet": _normalize_version_text(m.group(4))})
        return out

    new_findings = _parse(new_m.group(1) if new_m else "")
    resolved_keys = {(f["file"], f["klass"], f["snippet"])
                     for f in _parse(resolved_m.group(1) if resolved_m else "")}
    artifacts, genuine = [], []
    for f in new_findings:
        key = (f["file"], f["klass"], f["snippet"])
        (artifacts if key in resolved_keys else genuine).append(f)
    return artifacts, genuine


def refreeze_security_baseline(vault_root: str) -> Tuple[bool, str]:
    """Step 5.7 — security baseline release-time handling (Rule #70).

    Runs the baseline checker. CLEAN -> nothing to do. Version-text
    artifacts -> re-freeze with --update (the checker's own sanctioned
    release-time path). GENUINE new finding -> (False, detail): the
    release aborts loudly. Missing checker -> skip (suite backstop).
    Never raises.
    """
    checker = os.path.join(vault_root,
                           *_SECURITY_CHECKER_REL.split(os.sep))
    if not os.path.exists(checker):
        return (True, "skipped - checker not found (suite backstop)")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run([sys.executable, "-B", checker],
                              cwd=vault_root, capture_output=True,
                              text=True, timeout=300, env=env)
        out = proc.stdout + proc.stderr
    except (subprocess.TimeoutExpired, OSError) as err:
        return (False, f"security baseline checker failed: {err}")
    if "VERDICT: CLEAN" in out:
        return (True, "clean - no re-freeze needed")
    artifacts, genuine = classify_baseline_findings(out)
    if genuine:
        return (False, "genuine new security finding(s) - fix or re-freeze "
                       "manually: " + "; ".join(
                           f"{g['file']} [{g['klass']}]" for g in genuine[:5]))
    if not artifacts:
        return (False, f"checker reports NEW findings but output is "
                       f"unparseable: {out[-200:]}")
    try:
        proc = subprocess.run([sys.executable, "-B", checker, "--update"],
                              cwd=vault_root, capture_output=True,
                              text=True, timeout=300, env=env)
    except (subprocess.TimeoutExpired, OSError) as err:
        return (False, f"baseline --update failed: {err}")
    if proc.returncode != 0:
        return (False, f"baseline --update failed: rc={proc.returncode}")
    return (True, f"re-frozen: {len(artifacts)} version artifact(s)")


# ---------------------------------------------------------------------------
# Step 7 — full-suite release verification (T12 item 5)
# ---------------------------------------------------------------------------

def default_full_suite(vault_root: str) -> Tuple[bool, List[str]]:
    """Step 7 — the T12 item 5 full-suite verification at release time.

    The canonical runner (and_os/bin/run_tests.py) — subset runs are not
    closeout evidence (12.12: 28 failures hid behind a subset while every
    gate stayed green). PYTHONDONTWRITEBYTECODE is forced so the release
    run cannot litter __pycache__ (Rule #71). Missing runner -> skip
    (suite backstop). Never raises.
    """
    runner = os.path.join(vault_root, "and_os", "bin", "run_tests.py")
    if not os.path.exists(runner):
        return (True, ["skipped - runner not found (suite backstop)"])
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run([sys.executable, "-B", runner],
                              cwd=vault_root, capture_output=True,
                              text=True, timeout=1800, env=env)
    except subprocess.TimeoutExpired:
        return (False, ["run_tests.py timed out (30 min cap)"])
    out = proc.stdout + proc.stderr
    m = re.search(r"(\d+) failed", out)
    if m and int(m.group(1)) > 0:
        failed = [line.strip() for line in out.splitlines()
                  if line.startswith("FAILED")]
        return (False, failed[:10] or [f"{m.group(1)} test failure(s)"])
    if proc.returncode != 0:
        return (False, [f"run_tests.py exit {proc.returncode}: {out[-300:]}"])
    return (True, [])


def run_release_pipeline(
    vault_root: str,
    version: str,
    summary: str,
    changes: List[str],
    release_type: str = "MINOR",
    components: str = "core",
    gate: bool = False,
    checkpoint: bool = True,
    checkpoint_fn: Optional[Callable[[str], bool]] = None,
    gate_runner: Optional[Callable[[str], Tuple[bool, str]]] = None,
    projector: Optional[Callable[[], Dict[str, Any]]] = None,
    recorder: Optional[Callable[[Dict[str, Any]], Any]] = None,
    version_projections: Optional[Callable[[str], Tuple[bool, List[str]]]] = None,
    verifier: Optional[Callable[[], Tuple[bool, List[str]]]] = None,
    code_parity: Optional[Callable[[], Tuple[bool, List[str], int]]] = None,
    baseline_refreeze: Optional[Callable[[], Tuple[bool, str]]] = None,
    suite_runner: Optional[Callable[[], Tuple[bool, List[str]]]] = None,
) -> Dict[str, Any]:
    """Executes the canonical release pipeline.

    Returns {"ok": bool, "errors": [...], "log": [...], "version": str}.
    The injectable seams (checkpoint_fn / gate_runner / projector / recorder /
    version_projections / verifier) exist for the test suite; defaults are
    the real building blocks.
    """
    log: List[str] = []

    # 1. Quality gate (read-only precondition).
    if gate:
        _gate = gate_runner or default_quality_gate
        passed, detail = _gate(vault_root)
        if not passed:
            raise ReleaseAbortError(f"quality gate failed: {detail}")
        log.append(f"gate: {detail}")

    # 2. Pre-release CoW checkpoint.
    if checkpoint:
        _checkpoint = checkpoint_fn or (lambda name: default_checkpoint(vault_root, name))
        cp_name = f"pre-release-{version}"
        if not _checkpoint(cp_name):
            return {"ok": False, "errors": [f"pre-release checkpoint '{cp_name}' failed — aborted before any write"],
                    "log": log, "version": version}
        log.append(f"checkpoint: {cp_name}")

    # 3. Canonical write — the single manual write (SSoT).
    canonical_path = os.path.join(vault_root, "and_os", "etc", "system.json")
    with open(canonical_path, "r", encoding="utf-8") as handle:
        canonical = json.load(handle)
    old_version = canonical.get("version")
    canonical["version"] = version
    tmp_path = canonical_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(canonical, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(tmp_path, canonical_path)
    log.append(f"canonical: {old_version} -> {version}")

    # 4. Root projection — fresh canonical_sha256 (closes R3-VER-1).
    _project = projector or manifest_projector.project_root
    _project()
    log.append("projection: root system.json regenerated")

    # 5. Ledger (kernel, I-1: composed, not modified).
    _record = recorder or _default_recorder
    _record({"version": version, "summary": summary, "changes": changes,
             "release_type": release_type, "components": components})
    log.append("ledger: SQLite + CHANGELOG + RELEASE_LEDGER + fast index")

    # 5.5. Document/config version projections (audit 28.11, F1): the
    # SYSTEM.md marker, toolchain.lock (Rule #68), the SECURITY export
    # matrix. A loud failure here aborts the release the same way a
    # broken integrity verify does — never a silent green release.
    _project_versions = version_projections or (
        lambda v: sync_version_projections(vault_root, v))
    proj_ok, proj_errors = _project_versions(version)
    if not proj_ok:
        log.append(f"projections: FAIL ({len(proj_errors)} error(s))")
        return {"ok": False, "errors": list(proj_errors), "log": log,
                "version": version}
    log.append("projections: SYSTEM.md + toolchain.lock + SECURITY matrix synced")

    # 5.6. Code version parity sync (1.9.0 release learnings): the manifest
    # chain does not touch the CODE version surface — banner literals,
    # fallback literals, blueprint, context docs. Without this step the
    # version gates go red right after a successful release.
    if old_version:
        _parity = code_parity or (lambda: sync_code_version_parity(
            vault_root, old_version, version))
        parity_ok, parity_errors, parity_count = _parity()
        if not parity_ok:
            log.append(f"code-parity: FAIL ({len(parity_errors)} error(s))")
            return {"ok": False, "errors": list(parity_errors), "log": log,
                    "version": version}
        log.append(f"code-parity: {parity_count} file(s) synced to v{version}")
    else:
        log.append("code-parity: skipped (old version unknown)")

    # 5.7. Security baseline release-time handling (Rule #70): version-text
    # artifacts are re-frozen automatically; a GENUINE new finding aborts
    # the release loudly — new risk is never absorbed silently.
    _refreeze = baseline_refreeze or (
        lambda: refreeze_security_baseline(vault_root))
    refreeze_ok, refreeze_msg = _refreeze()
    if not refreeze_ok:
        log.append("security-baseline: FAIL")
        return {"ok": False, "errors": [refreeze_msg], "log": log,
                "version": version}
    log.append(f"security-baseline: {refreeze_msg}")

    # 6. Post-release integrity verify — loud on failure.
    _verify = verifier or (lambda: manifest_projector.verify_projection())
    verified, verify_errors = _verify()
    if not verified:
        log.append(f"verify: FAIL ({len(verify_errors)} error(s))")
        return {"ok": False, "errors": list(verify_errors), "log": log, "version": version}
    log.append("verify: projection integrity OK")

    # 7. Full-suite verification (T12 item 5) — a release is the ultimate
    # and_os mutation; subset runs are not closeout evidence (12.12: 28
    # failures hid behind a subset while every gate stayed green).
    _suite = suite_runner or (lambda: default_full_suite(vault_root))
    suite_ok, suite_errors = _suite()
    if not suite_ok:
        log.append(f"full-suite: FAIL ({len(suite_errors)} error(s))")
        return {"ok": False, "errors": list(suite_errors), "log": log,
                "version": version}
    log.append("full-suite: green (T12 item 5 closeout evidence)")
    for note in suite_errors:
        log.append(f"full-suite: {note}")
    return {"ok": True, "errors": [], "log": log, "version": version}
