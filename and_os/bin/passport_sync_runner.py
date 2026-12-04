#!/usr/bin/env python3
"""
passport_sync_runner.py — Passport sync wrapper for the Pulsar passports.

Runs the library-level PulsarPassportSync (and_os/lib/pulsar/passport_sync.py)
so the Nero/pulsar/ passports stay in parity with the physical Pulsar Space
(./pulsar/) under the single control plane
(audit R2, WI-4.7).

Schedule: daily 06:30 cron via and_os/etc/services.json (id=passport_sync).
Re-registered 26.11 (core finish 2, the operator GO) - the original services.json
entry was lost, leaving the runner orphaned with a stale docstring (f7 core
finish audit found the claim of a scheduler that no longer existed).
Also runnable manually: graceful no-op (rc=0) when the space is absent.
"""

import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
from pathlib import Path
from typing import Any, Dict

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "../.."))
sys.path.insert(0, VAULT_ROOT)

from and_os.lib.pulsar.passport_sync import PulsarPassportSync  # noqa: E402


def main() -> int:
    try:
        result: Dict[str, Any] = PulsarPassportSync(vault_root=Path(VAULT_ROOT)).sync()
        print(
            f"passport_sync OK: total={result['total_apps']} "
            f"created={len(result['created'])} updated={len(result['updated'])}"
        )
        return 0
    except Exception as err:
        print(f"passport_sync FAILED: {type(err).__name__}: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
