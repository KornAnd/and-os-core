#!/usr/bin/env python3
"""Weekly architecture depth sweep (Wave C / C4, 27.11, session dev_1795804477570).

Runs the deslop-please Python port (type-resolved lints: module-cycle, tangle,
field-leak, shallow-module, wide-directory, long-file) over and_os/ with the
frozen ratchet and persists two artifacts:

  and_os/var/audits/ARCH_DESLOP_WEEKLY.md   human report (prod findings),
                                            overwritten weekly
  ~/.and_os/var/cache/arch_deslop_raw.txt   full raw port output,
                                            overwritten weekly

Rule #72 channel: arch_deslop_weekly in and_os/etc/var_retention.json
(registered before the first write).

Advisory by design: exit 0 when the sweep ran and the report was written,
regardless of how many unfrozen findings remain - they are the named backlog
(ARCH-CYCLE-1/2, ARCH-LONGFILE-1..4, ARCH_DESLOP_TRIAGE_2026-11-27.md),
visible every week until fixed. Exit 2 = the sweep itself failed (binary
missing, timeout, non-report exit code).
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DESKTOP_DEFAULT_TIMEOUT = 600
REPORT_REL = os.path.join("var", "audits", "ARCH_DESLOP_WEEKLY.md")
RAW_CACHE_REL = os.path.join("var", "cache", "arch_deslop_raw.txt")
ALLOW_REL = os.path.join("etc", "deslop_allow.txt")
MAX_REPORT_FINDINGS = 40


def _and_os_root() -> Path:
    """The script lives in and_os/bin/, so the and_os root is one level up."""
    return Path(__file__).resolve().parents[1]


def _find_deslop() -> Path:
    candidate = Path.home() / ".cargo" / "bin" / "deslop-please"
    if candidate.is_file():
        return candidate
    found = shutil.which("deslop-please")
    if found:
        return Path(found)
    raise RuntimeError(
        "deslop-please binary not found (expected ~/.cargo/bin/deslop-please); "
        "reinstall: cargo install --git https://github.com/Bor4brn/deslop-please deslop-please"
    )


def _node_bin_dir() -> Optional[str]:
    """The bin dir hosting node + scip-python (the npm prefix), or None.

    30.11 (reliability wave): the launchd cron child inherits the minimal
    PATH (/usr/bin:/bin:/usr/sbin:/sbin) — scip-python ships in the node
    prefix (/opt/homebrew/bin on this machine), which is NOT on it: the
    30.11 09:30 run exited 2 with 'scip-python is not installed' while the
    interactive shell found it fine. scip-python and node share the prefix
    bin dir, so the node location is the resolver anchor; the explicit
    prefix list mirrors the _find_deslop fallback pattern (a bare
    shutil.which would fail inside the cron child too).
    """
    found = shutil.which("node")
    if found:
        return os.path.dirname(found)
    for prefix in ("/opt/homebrew/bin", "/usr/local/bin",
                   str(Path.home() / ".local" / "bin")):
        if (Path(prefix) / "node").is_file():
            return prefix
    return None


def _sweep_env(and_os: Path) -> Dict[str, str]:
    """The port calls a bare scip-python, which must see the project venv
    (system python's pip fails metadata resolution - trial finding, 27.11)."""
    venv = and_os / ".venv"
    env = dict(os.environ)
    env["VIRTUAL_ENV"] = str(venv)
    prefix = f"{venv / 'bin'}"
    node_dir = _node_bin_dir()
    if node_dir:
        prefix = f"{prefix}:{node_dir}"
    env["PATH"] = f"{prefix}:{env.get('PATH', '/usr/bin:/bin')}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_sweep(and_os: Path, allow: Path, binary: Path,
              timeout: int = DESKTOP_DEFAULT_TIMEOUT) -> Tuple[str, int, str]:
    """Run the port; returns (stdout, returncode, stderr).

    Return code 0 = clean, 1 = findings present (both are reportable);
    anything else is a real failure.
    """
    try:
        proc = subprocess.run(
            [str(binary), "--language", "python", "--allow", str(allow)],
            cwd=str(and_os), env=_sweep_env(and_os),
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as err:
        raise RuntimeError(f"deslop-please timed out after {timeout}s") from err
    except OSError as err:
        raise RuntimeError(f"deslop-please could not start: {err}") from err
    if proc.returncode not in (0, 1):
        raise RuntimeError(
            f"deslop-please exit {proc.returncode} (not 0/1); stderr: "
            f"{proc.stderr[-500:]}"
        )
    return proc.stdout, proc.returncode, proc.stderr


def parse_findings(raw: str) -> Tuple[List[str], int]:
    """Split the raw report into prod finding blocks and a noise count.

    A finding block starts at an `error[<lint>]` header. It is shadow noise
    when any path-like token in the block (backticked or after `-->`) lives
    under var/ (module paths are written and-os::var::...). The port has no
    exclude config, so dev_snapshots/vault_shadow copies light up otherwise
    (C3 triage decision: filter here, keep the raw intact).
    """
    blocks: List[List[str]] = []
    current: List[str] = []
    for line in raw.splitlines():
        if line.startswith("error["):
            if current:
                blocks.append(current)
            current = [line]
        elif current:
            current.append(line)
    if current:
        blocks.append(current)

    prod: List[str] = []
    noise = 0
    for block in blocks:
        tokens = []
        for line in block:
            arrow = line.find("-->")
            if arrow != -1:
                tokens.append(line.split("-->", 1)[1].strip().split(":")[0])
            tokens.extend(t.strip("`") for t in line.split("`") if t.strip("`"))
        is_noise = any(
            t.startswith("var/") or t.startswith("and-os::var::") for t in tokens
        )
        if is_noise:
            noise += 1
        else:
            prod.append(block[0])
    return prod, noise


def _tool_version(binary: Path) -> str:
    try:
        proc = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, timeout=15
        )
        return proc.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def write_report(root: Path, raw: str, prod: List[str], noise: int,
                 duration: float, version: str, allow_entries: int) -> Path:
    lint_counts: Dict[str, int] = {}
    for line in prod:
        lint = line.split("[", 1)[1].split("]", 1)[0]
        lint_counts[lint] = lint_counts.get(lint, 0) + 1
    unfrozen = sum(
        1 for line in prod if line.startswith("error[module-cycle]")
        or line.startswith("error[long-file]")
    )
    shown = prod[:MAX_REPORT_FINDINGS]
    more = len(prod) - len(shown)
    lines = [
        "# Architecture Depth Sweep - weekly (advisory)",
        "",
        f"**Run:** {time.strftime('%Y-%m-%d %H:%M:%S')} · "
        f"**tool:** {version} · **duration:** {duration:.0f}s",
        f"**Ratchet:** {allow_entries} frozen entries in etc/deslop_allow.txt "
        "(cap 200, channel deslop_allow)",
        "",
        "## Prod findings (unfrozen debt stays visible until fixed)",
        "",
        "| Lint | Count |",
        "|---|---|",
    ]
    for lint in sorted(lint_counts):
        lines.append(f"| {lint} | {lint_counts[lint]} |")
    lines += [
        "",
        f"**Backlog watch:** {unfrozen} of {len(prod)} are named backlog "
        "(ARCH-CYCLE-*, ARCH-LONGFILE-* per and_os/var/audits/"
        "ARCH_DESLOP_TRIAGE_2026-11-27.md) - the weekly goal is a monotonic "
        "drop to 0.",
        "",
        "### Findings",
        "",
    ]
    lines += [f"- {line}" for line in shown]
    if more:
        lines.append(f"- …and {more} more (full list in the raw dump)")
    lines += [
        "",
        f"**Shadow noise filtered out of this report:** {noise} findings under "
        "`var/` (dev_snapshots/vault_shadow copies; the port has no exclude "
        "config - kept in the raw dump, not frozen per C3).",
        "",
        f"Raw dump: `~/.and_os/var/cache/{RAW_CACHE_REL}`",
        "",
    ]
    report = root / REPORT_REL
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def main() -> int:
    and_os = _and_os_root()
    binary = _find_deslop()
    allow = and_os / ALLOW_REL
    raw_cache = Path.home() / ".and_os" / RAW_CACHE_REL
    started = time.time()
    try:
        raw, _rc, _stderr = run_sweep(and_os, allow, binary)
        prod, noise = parse_findings(raw)
        raw_cache.parent.mkdir(parents=True, exist_ok=True)
        raw_cache.write_text(raw, encoding="utf-8")
        allow_entries = sum(
            1 for line in allow.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ) if allow.is_file() else 0
        report = write_report(and_os, raw, prod, noise,
                              time.time() - started, _tool_version(binary),
                              allow_entries)
    except RuntimeError as err:
        sys.stderr.write(f"[arch_deslop_weekly] FAIL: {err}\n")
        return 2
    except OSError as err:
        sys.stderr.write(f"[arch_deslop_weekly] FAIL: {err}\n")
        return 2
    print(f"arch_deslop_weekly: prod={len(prod)} noise={noise} "
          f"report={report.relative_to(and_os)} raw={raw_cache}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
