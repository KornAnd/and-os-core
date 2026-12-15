#!/usr/bin/env python3
"""
effectiveness_baseline.py — honest effectiveness baseline for AnD os
(W-PATH-AUDIT effectiveness audit, Stage-4 "close the measurement loop",
12.12).

WHY THIS IS HONEST (the key design constraint): the effectiveness audit
found that TELEMETRY-BASED effectiveness is RETROSPECTIVELY CONTAMINATED —
the Stage-2 sentinel fix (12.12) introduced 'unrecorded', but the ~429
pre-fix rows carry route=ok / result=new that are DEFAULTS, not assessments
(indistinguishable from real ones). So a naive "93.7% assessed" is fake.
This baseline therefore SEPARATES:

  CLEAN objective signals (uncontaminated, measured):
    - routing eval accuracy (Ring 3.6, clean-room subagent, 12 benchmarks)
    - rule-validator coverage (Stage-3 registry: machine / implicit /
      process / structural-candidate)

  TELEMETRY-based signals (CAVEATED — contamination + confounding):
    - assessment coverage: reported WITH the pre-fix-contamination caveat;
      the CLEAN going-forward signal is the 'unrecorded' RATE (it only
      exists post-fix, so it unambiguously marks non-assessment; it becomes
      a clean discipline metric as the journal turns over via compaction)
    - zero-usage skills: CONFOUNDED by under-logging (telemetry records only
      the primary skill + QUICK mode is exempt), so "never used" is NOT
      proof of non-use.

This tool reports the honest read; it does NOT pretend contaminated data is
clean. Run on demand (the telemetry metrics need journal turnover to be
fully clean; the objective signals are clean now).
"""

import datetime
import glob
import json
import os
import sys

sys.dont_write_bytecode = True  # Rule #71.

HERE = os.path.dirname(os.path.abspath(__file__))
AND_OS = os.path.abspath(os.path.join(HERE, ".."))
VAULT_ROOT = os.path.abspath(os.path.join(AND_OS, ".."))
if AND_OS not in sys.path:
    sys.path.insert(0, AND_OS)

TELEMETRY = os.path.join(AND_OS, "lib", "skills", "telemetry.md")
RULE_COVERAGE = os.path.join(AND_OS, "etc", "rule_validator_coverage.json")
ROUTING_LOG = os.path.join(AND_OS, "etc", "eval", "routing_eval_decisions.json")

ASSESSED_ROUTES = {"ok", "manual", "missed"}
ASSESSED_RESULTS = {"new", "reused"}


def _routing():
    if not os.path.exists(ROUTING_LOG):
        return {"status": "not-run", "note": "no decision log (Ring 3.6)"}
    return {"status": "measured",
            "note": "see Ring 3.6 (clean-room eval, baseline 98.7% on 12.12, "
                    "12 benchmarked skills)"}


def _rule_coverage():
    if not os.path.exists(RULE_COVERAGE):
        return {"status": "registry-absent"}
    with open(RULE_COVERAGE, encoding="utf-8") as fh:
        reg = json.load(fh)
    return {"status": "measured", "counts": reg.get("_counts"),
            "total": reg.get("_total")}


def _telemetry():
    from collections import Counter
    route, result = Counter(), Counter()
    total = 0
    skills_used = set()
    if not os.path.exists(TELEMETRY):
        return {"status": "no-journal"}
    with open(TELEMETRY, encoding="utf-8") as fh:
        for line in fh:
            if not line.startswith("- 202"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 12:
                continue
            total += 1
            route[parts[4]] += 1
            result[parts[8]] += 1
            skills_used.add(parts[2])
    assessed_route = sum(route[k] for k in ASSESSED_ROUTES)
    assessed_result = sum(result[k] for k in ASSESSED_RESULTS)
    unrec_route = route.get("unrecorded", 0)
    unrec_result = result.get("unrecorded", 0)
    # zero-usage (confounded)
    all_skills = {d for d in os.listdir(os.path.join(AND_OS, "lib", "skills"))
                  if os.path.isdir(os.path.join(AND_OS, "lib", "skills", d))
                  and not d.startswith(".")}
    used_norm = {s.replace(".", "-").replace("_", "-") for s in skills_used}
    never = sorted(s for s in all_skills
                   if s.replace("_", "-") not in used_norm and s not in used_norm)
    return {
        "status": "measured", "total_rows": total,
        "assessment_coverage_contaminated": {
            "route_assessed_pct": round(assessed_route / total * 100, 1) if total else 0,
            "result_assessed_pct": round(assessed_result / total * 100, 1) if total else 0,
            "CAVEAT": "pre-fix rows (route=ok/result=new) are DEFAULTS, not "
                      "assessments — the % above is INFLATED by contamination; "
                      "do NOT read it as discipline",
        },
        "going_forward_clean_signal": {
            "route_unrecorded": unrec_route,
            "result_unrecorded": unrec_result,
            "route_unrecorded_pct": round(unrec_route / total * 100, 1) if total else 0,
            "NOTE": "'unrecorded' exists ONLY post-fix → unambiguous "
                    "non-assessment; becomes a clean discipline metric as "
                    "compaction ages out pre-fix rows",
        },
        "zero_usage_skills": {
            "count": len(never), "of": len(all_skills),
            "CAVEAT": "CONFOUNDED by under-logging (primary-skill only + "
                      "QUICK exempt) — NOT proof of non-use; some are "
                      "zero-by-design (decisions.md D-2026-11-24-01)",
            "names": never,
        },
    }


def main():
    baseline = {
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "clean_objective_signals": {
            "routing_eval": _routing(),
            "rule_validator_coverage": _rule_coverage(),
        },
        "telemetry_based_caveated": _telemetry(),
        "honest_read": (
            "Clean effectiveness IS measured (routing eval, rule coverage). "
            "Telemetry effectiveness is RETROSPECTIVELY CONTAMINATED (pre-fix "
            "defaults) + CONFOUNDED (under-logging) — it is a GOING-FORWARD "
            "discipline metric ('unrecorded' rate), clean only as the journal "
            "turns over. Do NOT read the contaminated assessment-% as truth."
        ),
    }
    print(json.dumps(baseline, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
