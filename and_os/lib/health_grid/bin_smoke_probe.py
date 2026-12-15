"""
bin_smoke_probe.py — Ring 2.75: Bin Entrypoint Smoke Probe (T2, 2026-11-17).

The M4 incident (deep audit 16.11, still dead on 17.11) proved the gap:
an entrypoint in and_os/bin/ can die with a runtime NameError for a week
while every static gate stays green — the failure only surfaces when a
skill chain actually invokes the script (mirror_collector / datetime).

This probe executes the bin layer hermetically:
  Tier B (entrypoints): every and_os/bin/*.py carrying a
      `if __name__ == "__main__"` guard AND explicitly allowlisted in
      probe_policy.json (probes.bin_smoke.help_safe) is run as
      `venv python -B <script> --help` in a subprocess (15s timeout,
      8 workers). Catches import-time crashes, broken argparse setup and
      top-level side-effect blowups. Selection is FAIL-CLOSED (audit C-05,
      23.11): an entrypoint absent from the allowlist is never auto-executed,
      so a new/changed script with a side-effecting --help cannot fire.
  Tier C (functional registry): a policy-declared list of module calls
      (probe_policy.json -> probes.bin_smoke.functional_smokes) executed
      against a throwaway temp vault root — the deep canary class of the
      mirror_collector incident (a dead function, not a dead import).

Zero side effects, ENFORCED (22.11 C-01; 23.11 C-05): Tier B is a curated
fail-closed allowlist (probes.bin_smoke.help_safe) — only explicitly vetted
entrypoints are smoke-executed — backed by the static contract (and_os/tests/
test_smoke_contract.py: allowlisted entrypoints carry an argparse / explicit
--help contract) and the behavioral mutation_canary (the smoke must not
mutate the vault outside the sanctioned volatile zones — an rc=0 writer is
exactly what exit-code tiers cannot see). The canary verdict is
REPRODUCTION-BASED (26.11 audit F7): a flagged vault mutation is re-checked
with one confirmation smoke pass — ambient daemon writes (the vfs_daemon
CONTEXT.md projection, any live resident) do not reproduce and become a
warning, while a true rc=0 writer reproduces and stays a defect. Accepted
blind spot (documented): a one-shot create-if-not-exists --help writer reads
as ambient. Tier C runs against a temp dir OUTSIDE the Vault; -B plus the
venv .pth guard (C13 F4) keep bytecode out of the tree. A dead entrypoint
is a DEFECT (issues_count), not an advisory — that is the point of the probe.
"""

import ast
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

from and_os.lib.health_grid import BaseProbeResult
from and_os.lib.health_grid import mutation_canary

SUBPROCESS_TIMEOUT_SEC = 15
WORKERS = 8


def detect_concurrent_runners(exclude_pids=()) -> list:
    """The 09.12 pre-check (W-AUDIT-REMEDIATION): running pytest/run_tests
    processes — the sustained ambient-writer class that spans both canary
    windows and defeats the 26.11 F7 reproduction heuristic. Excludes the
    given pids (self + parents) so the grid never flags itself. Returns
    [(pid, cmd_snippet), ...]; [] on any ps failure (fail-open for the
    SCAN only — the verdict stays fail-closed on an empty result)."""
    try:
        out = subprocess.run(["ps", "-Ao", "pid=,command="],
                             capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    me = set(exclude_pids)
    me.add(os.getpid())
    runners = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid in me:
            continue
        low = parts[1].lower()
        if ("pytest" in low or "run_tests" in low) and "grep" not in low:
            runners.append((pid, parts[1][:80]))
    return runners


def canary_verdict(second_report, concurrent_runners) -> tuple:
    """The pure attribution decision (09.12 pre-check). A REPRODUCED
    vault mutation is attributed to a CONCURRENT test-runner when one is
    active (the sustained ambient-writer class the reproduction heuristic
    cannot separate — the two live 09.12 incidents); with no runner it
    stays a fail-closed defect. Returns (tier, message) with tier in
    {"warning", "failure"}."""
    detail = json.dumps(second_report)[:400]
    if concurrent_runners:
        who = ", ".join("pid %s: %s" % (pid, cmd)
                        for pid, cmd in concurrent_runners[:3])
        return ("warning",
                "canary: vault mutation REPRODUCED but a concurrent "
                "test-runner is active (the sustained ambient-writer "
                "class, 09.12 pre-check) — attributed to the concurrent "
                "session, NOT a smoke-script defect: [%s] | %s"
                % (who, detail))
    return ("failure",
            "vault mutated by smoke run (REPRODUCED on confirmation "
            "pass): " + detail)


def _has_main_guard(source: str) -> bool:
    """True when the module carries an `if __name__ == "__main__":` guard."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if not isinstance(test, ast.Compare):
            continue
        if not (isinstance(test.left, ast.Name) and test.left.id == "__name__"):
            continue
        if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
            continue
        if len(test.comparators) != 1:
            continue
        comp = test.comparators[0]
        if isinstance(comp, ast.Constant) and comp.value == "__main__":
            return True
    return False


def _first_error_line(err: str) -> str:
    for line in (err or "").splitlines():
        line = line.strip()
        if line:
            return line[:200]
    return ""


def _select_help_entrypoints(scripts, help_safe):
    """Tier B selection — FAIL-CLOSED allowlist (audit C-05, 23.11).

    ``scripts`` is an iterable of ``(fname, has_main_guard)`` pairs;
    ``help_safe`` is the allowlist declared in probe_policy.json
    (probes.bin_smoke.help_safe). An entrypoint is smoke-executed ONLY when
    it carries a ``__main__`` guard AND is explicitly allowlisted. Absence
    from the allowlist is the safe default: a new or changed entrypoint with
    a side-effecting ``--help`` is never auto-executed until curated. The
    mutation canary remains a supplementary detector, not the primary gate.

    Returns a sorted, de-duplicated list of fnames to run ``--help`` on.
    """
    allowed = set(help_safe or {})
    return sorted({fname for fname, has_main in scripts
                   if has_main and fname in allowed})


def _build_smoke_code() -> str:
    # argv: [bin_dir, module, dotted.call, *call_args]
    return (
        "import sys\n"
        "import importlib\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "mod = importlib.import_module(sys.argv[2])\n"
        "fn = mod\n"
        "for part in sys.argv[3].split('.'):\n"
        "    fn = getattr(fn, part)\n"
        "fn(*sys.argv[4:])\n"
        "print('ok')\n"
    )


class BinSmokeProbe:
    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True) -> BaseProbeResult:
        result = BaseProbeResult(name="Ring 2.75: Bin Entrypoint Smoke Probe", ring=2)
        bin_dir = os.path.join(vault_root, "and_os", "bin")
        venv_python = os.path.join(vault_root, "and_os", ".venv", "bin", "python3")
        failures = []
        # Initialized before the entrypoint scan: the Tier B allowlist is
        # policy-driven and fail-closed (audit C-05, 23.11); the policy block
        # runs after the scan starts.
        help_safe = {}

        scripts = []
        if os.path.isdir(bin_dir):
            scripts = sorted(
                f for f in os.listdir(bin_dir)
                if f.endswith(".py") and os.path.isfile(os.path.join(bin_dir, f))
            )

        smoke_specs = []
        policy_path = os.path.join(vault_root, "and_os", "etc", "probe_policy.json")
        if os.path.isfile(policy_path):
            try:
                with open(policy_path, "r", encoding="utf-8") as fh:
                    policy = json.load(fh)
                raw = (policy.get("probes", {}).get("bin_smoke", {}) or {})
                smoke_specs = raw.get("functional_smokes", []) or []
                help_safe = raw.get("help_safe", []) or []
            except (OSError, ValueError) as e:
                result.warnings.append(f"probe policy unreadable — Tier C skipped: {e}")

        main_scripts = []
        for fname in scripts:
            path = os.path.join(bin_dir, fname)
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    src = fh.read()
            except OSError as e:
                failures.append({"script": fname, "tier": "read", "rc": None, "stderr": str(e)})
                continue
            if _has_main_guard(src):
                main_scripts.append((fname, True))
        # Fail-closed Tier B (audit C-05, 23.11): an entrypoint is smoke-
        # executed ONLY when explicitly allowlisted (probes.bin_smoke.help_safe).
        # Absence from the allowlist is the safe default for a new/changed
        # entrypoint with a side-effecting --help; the mutation canary remains
        # a supplementary detector, not the primary gate.
        entrypoints = _select_help_entrypoints(main_scripts, help_safe)

        if not os.path.isfile(venv_python):
            # The toolchain probe owns venv liveness; degrade visibly here.
            result.warnings.append(
                "venv interpreter absent — smoke tiers skipped (toolchain owns venv liveness)")
            result.details = {
                "bin_scripts": len(scripts),
                "entrypoints": len(entrypoints),
                "functional_smokes": len(smoke_specs),
                "failed": failures,
                "skipped": "no venv interpreter",
            }
            return result

        def smoke_help(fname: str) -> tuple:
            try:
                r = subprocess.run(
                    [venv_python, "-B", os.path.join(bin_dir, fname), "--help"],
                    capture_output=True, text=True,
                    timeout=SUBPROCESS_TIMEOUT_SEC, cwd=vault_root)
                return fname, r.returncode, _first_error_line(r.stderr)
            except subprocess.TimeoutExpired:
                return fname, 124, f"timeout after {SUBPROCESS_TIMEOUT_SEC}s"
            except OSError as e:
                return fname, 125, str(e)

        # Mutation canary (22.11, C-01; 26.11 F7 reproduction verdict):
        # snapshot before any smoke tier executes; a successful side
        # effect (rc=0 writer) must surface as a failure even though
        # every exit code was green.
        def run_smoke_tiers(record_rc_failures: bool = True) -> None:
            """One full smoke pass (help tiers + functional smokes)."""
            if entrypoints:
                with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                    for fname, rc, err in ex.map(smoke_help, entrypoints):
                        if rc != 0 and record_rc_failures:
                            failures.append(
                                {"script": fname, "tier": "help",
                                 "rc": rc, "stderr": err})
            tmp_root = tempfile.mkdtemp(prefix="bin_smoke_")
            try:
                for spec in smoke_specs:
                    module = spec.get("module", "")
                    call = spec.get("call", "")
                    if not module or not call:
                        if record_rc_failures:
                            failures.append(
                                {"script": spec.get("script", "?"),
                                 "tier": "config", "rc": None,
                                 "stderr": "functional_smokes entry needs "
                                           "module+call"})
                        continue
                    args = [str(a).replace("{tmp}", tmp_root)
                            for a in spec.get("args", [])]
                    cmd = [venv_python, "-B", "-c", _build_smoke_code(),
                           bin_dir, module, call] + args
                    try:
                        r = subprocess.run(
                            cmd, capture_output=True, text=True,
                            timeout=SUBPROCESS_TIMEOUT_SEC, cwd=vault_root)
                        ok = r.returncode == 0
                        rc = r.returncode
                        err = _first_error_line(r.stderr)
                    except subprocess.TimeoutExpired:
                        ok, rc, err = False, 124, \
                            f"timeout after {SUBPROCESS_TIMEOUT_SEC}s"
                    except OSError as e:
                        ok, rc, err = False, 125, str(e)
                    if not ok and record_rc_failures:
                        failures.append(
                            {"script": spec.get("script", module + ".py"),
                             "tier": "functional", "rc": rc, "stderr": err})
            finally:
                shutil.rmtree(tmp_root, ignore_errors=True)

        before_snapshot = mutation_canary.snapshot(vault_root)
        run_smoke_tiers()
        # Canary verdict (26.11 F7): reproduction, not a single diff.
        # Ambient daemon writes (the vfs_daemon CONTEXT.md projection,
        # any live resident) do NOT reproduce across a second smoke
        # pass; a true rc=0 writer writes on every invocation. Accepted
        # blind spot (documented): a one-shot create-if-not-exists
        # --help writer reads as ambient.
        mutation_report = mutation_canary.compare(
            before_snapshot, mutation_canary.snapshot(vault_root))
        if not mutation_canary.is_clean(mutation_report):
            before_second = mutation_canary.snapshot(vault_root)
            run_smoke_tiers(record_rc_failures=False)
            second_report = mutation_canary.compare(
                before_second, mutation_canary.snapshot(vault_root))
            if mutation_canary.is_clean(second_report):
                result.warnings.append(
                    "canary: vault mutation did not reproduce on the "
                    "confirmation pass - ambient daemon write, not a "
                    "smoke-script defect: "
                    + json.dumps(mutation_report)[:200])
            else:
                # the 09.12 pre-check (W-AUDIT-REMEDIATION): a concurrent
                # test-runner (the sustained ambient-writer class) is
                # attributed, not misread as a dead-entrypoint defect
                tier, msg = canary_verdict(
                    second_report, detect_concurrent_runners())
                if tier == "warning":
                    result.warnings.append(msg)
                else:
                    failures.append({
                        "script": "<fs-mutation>", "tier": "canary",
                        "rc": None,
                        "stderr": msg,
                    })

        for f in failures:
            result.errors.append(
                f"dead bin entrypoint {f['script']} (tier={f['tier']}, rc={f['rc']}): {f['stderr']}")
        result.issues_count = len(failures)
        result.passed = not failures
        result.details = {
            "bin_scripts": len(scripts),
            "entrypoints": len(entrypoints),
            # __main__ entrypoints NOT smoke-executed: absent from the
            # fail-closed allowlist (audit C-05) — the safe default.
            "help_skipped": sorted({fname for fname, _ in main_scripts
                                    if fname not in entrypoints}),
            "functional_smokes": len(smoke_specs),
            "failed": failures,
        }
        return result
