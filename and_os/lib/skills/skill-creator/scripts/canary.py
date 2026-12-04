#!/usr/bin/env python3
"""
canary.py — High-speed smoke verification probe for skill-creator.
Offline, deterministic: imports the canonical validator and validates
this skill's own directory against the ABI spec (<300ms, no network).
"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.


def canary_test() -> int:
    sdir = Path(__file__).resolve().parent
    sys.path.insert(0, str(sdir))
    import validate_skill  # noqa: E402

    skill_dir = sdir.parent
    errors, _warnings = validate_skill.validate_skill_structure(skill_dir)
    if errors:
        sys.stderr.write(f"self-validation failed: {errors}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(canary_test())
