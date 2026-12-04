"""
adherence_probe.py — Ring 2.9: Rule Adherence Measurement Probe (R2).
Part of the Health Grid (and_os/lib/health_grid/).

Measures rule adherence from the telemetry journal (the only physical
record of what an agent actually did). Rules are judged by adherence,
not by freshness (guide-analysis R2, 22.11): a rule that is fresh but
routinely violated is failing.

Advisory by contract: violations are the MEASURED quantity (a context-
overload symptom), not a system defect. They surface as Grid warnings,
and the prescribed response is a context audit (5-cause model: missing
knowledge / stale source / load failure / rule ignored / rule
contradiction) — not more instructions.

Parses three journal line generations (backward compatible):
  12 fields: ... | files | notes | invoke                     (pre-R1)
  13 fields: ... | files | notes | recall | invoke             (R1, 22.11)
  14 fields: ... | files | notes | recall | violations | invoke (R2, 22.11)
"""

import os
import re

from and_os.lib.health_grid import BaseProbeResult

JOURNAL_REL_PATH = os.path.join("and_os", "lib", "skills", "telemetry.md")

# The 15 always-active T0 invariants of the Boot Protocol (root manifest,
# re-pinned 22.11; #75 promoted T9->T0 on 23.11 per the approved closeout
# scope). Numbered as reported in the violations field.
T0_RULES = {"0", "0.5", "3", "6", "9", "10", "11", "15", "19",
            "21", "41", "53", "55", "61", "69", "72", "75"}

DATE_PREFIX = re.compile(r"^- \d{4}-\d{2}-\d{2} \| ")
VIOLATION_TOKEN = re.compile(r"^\d+(?:\.\d+)?$")


def _violations_from_line(fields):
    """Returns the violations field of a 14-field task line, else None."""
    # Task lines end with the `invoke` action token.
    if len(fields) != 14 or fields[-1].strip() != "invoke":
        return None
    return fields[-2].strip()


def parse_journal(text):
    """Aggregates violation counts per rule over the journal text.

    Returns (by_rule, violations_total, lines_with_violations, lines_parsed).
    """
    by_rule = {}
    violations_total = 0
    lines_with_violations = 0
    lines_parsed = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not DATE_PREFIX.match(line):
            continue
        fields = [f.strip() for f in line.split(" | ")]
        lines_parsed += 1
        value = _violations_from_line(fields)
        if value is None or value == "-":
            continue
        for token in value.split(","):
            token = token.strip()
            if not VIOLATION_TOKEN.match(token):
                continue
            by_rule[token] = by_rule.get(token, 0) + 1
            violations_total += 1
        lines_with_violations += 1
    return by_rule, violations_total, lines_with_violations, lines_parsed


class AdherenceProbe:
    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True) -> BaseProbeResult:
        result = BaseProbeResult(name="Ring 2.9: Rule Adherence Measurement (R2)", ring=2)
        journal = os.path.join(vault_root, JOURNAL_REL_PATH)
        if not os.path.exists(journal):
            result.details["skipped"] = "telemetry journal not present"
            result.details["violations_total"] = 0
            result.issues_count = 0
            return result

        try:
            with open(journal, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as err:
            result.warnings.append(f"telemetry journal unreadable ({err}); adherence unmeasured")
            result.details["violations_total"] = 0
            result.issues_count = 0
            return result

        by_rule, total, lines_v, lines_parsed = parse_journal(text)
        t0_total = sum(n for rule, n in by_rule.items() if rule in T0_RULES)

        result.details.update({
            "lines_parsed": lines_parsed,
            "lines_with_violations": lines_v,
            "violations_total": total,
            "t0_violations": t0_total,
            "by_rule": by_rule,
        })

        # Advisory: the measured quantity is reported, T0 hits get a warning
        # pointing at the prescribed response (context audit, not instructions).
        for rule in sorted(r for r in by_rule if r in T0_RULES):
            result.warnings.append(
                f"T0 invariant No.{rule} violated in {by_rule[rule]} task line(s) - "
                f"prescribed response: context audit (R2 5-cause model), not more instructions")
        if total and t0_total == 0:
            result.warnings.append(
                f"{total} non-T0 rule violation(s) recorded this period - "
                f"see details.by_rule for the distribution")
        # Advisory contract: never counts issues, never fails the ring.
        result.issues_count = 0
        return result
