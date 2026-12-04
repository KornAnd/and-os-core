#!/usr/bin/env python3
"""
flake_probe_2511 — bounded deterministic probe for the 25.11 observed suite
collection flake (26.11 cleanup wave, s6).

History: one full-suite collect pass on 25.11 23:55 lost exactly 3 tests
(1589 vs 1592 — the telemetry_sync file's tests); 8+ subsequent collects and two full
runs were clean. Mechanism never identified. The 2-attempt loop breaker
(Rule #75) forbids chasing it unbounded; this probe is the bounded version:
N consecutive `pytest --collect-only -q` passes over the exact app-zone test
paths, counting collected tests each pass.

  exit 0 — all N counts identical (stable; the flake stays an unexplained
           one-off and is reported as such)
  exit 1 — counts diverge (the flake reproduced; the diverging pass indices
           and the delta are printed so the mechanism can be chased)
  exit 2 — usage/environment error

The probe is read-only: collect-only, no cacheprovider, no bytecode.
"""

import argparse
import os
import subprocess
import sys

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
PY = os.path.join(VAULT_ROOT, "and_os", ".venv", "bin", "python3")
TEST_PATHS = [
    os.path.join(VAULT_ROOT, "and_os", "tests"),
    os.path.join(VAULT_ROOT, "and_os", "opt", "apps", "cg_workspace", "tests"),
]


def collect_count() -> int:
    proc = subprocess.run(
        [PY, "-B", "-m", "pytest", "-p", "no:cacheprovider",
         "--collect-only", "-q"] + TEST_PATHS,
        capture_output=True, text=True, timeout=600, cwd=VAULT_ROOT)
    # "-q --collect-only" ends with "N tests collected in ..."
    for line in reversed(proc.stdout.splitlines()):
        if "tests collected" in line or "test collected" in line:
            for tok in line.split():
                if tok.isdigit():
                    return int(tok)
    raise RuntimeError(f"cannot parse collect count from: {proc.stdout[-300:]}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="suite collect flake probe (read-only)")
    parser.add_argument("--runs", type=int, default=10)
    args = parser.parse_args(argv)

    counts = []
    for i in range(1, args.runs + 1):
        n = collect_count()
        counts.append(n)
        print(f"run {i:2d}: {n} tests collected")
    distinct = sorted(set(counts))
    if len(distinct) == 1:
        print(f"STABLE: {args.runs} consecutive identical collects ({distinct[0]} tests)")
        print("Verdict: the 25.11 one-off is NOT reproduced; remains an observed "
              "unexplained flake (documented, not fixed, per Rule #75 2-attempt breaker).")
        return 0
    base = distinct[0]
    for i, n in enumerate(counts, start=1):
        if n != base:
            print(f"FLAKE REPRODUCED: run {i} collected {n} (base {base}, delta {n - base})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
