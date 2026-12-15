#!/usr/bin/env python3
"""
skill_metrics.py — deterministic 7-vector skill-metrics compiler
(F-R, 02.12 full audit P2; wave W-FR-METRICS-0312, dev_1796282463440).

Replaces the ad-hoc awk passes of the 24.11/02.12 metrics subagents:
every baseline becomes reproducible (fixed windows, --as-of, --json).

Sources (read-only, Rule #53: this compiler never writes):
  - the live journal and_os/lib/skills/telemetry.md
  - the monthly archives and_os/var/telemetry_archive_*.md
  - the legacy archive  and_os/lib/skills/telemetry_archive_*.md
  (rows are deduplicated by exact line: the 02.12 audit counted
  "3060 distinct rows" — the raw files carry heavy duplication)

Row classification (SSoT, the 03.12 discovery):
  - 12 fields + kind=task            -> task
  - 12 fields + kind=invoke          -> auto
  - 12 fields + other kind           -> corrupt
  - skill facade (sys.*/mcp.*, the 18.11 clarification #3)
                                      -> auto_facade (always, regardless
                                         of kind: the 29.11 contract made
                                         the CLI default kind "task", so
                                         auto_log_telemetry rows since
                                         29.11 carry kind=task — the
                                         facade overlay is the second
                                         line of defense until/with the
                                         base.py --kind invoke repair)
  - 11 fields (pre-contract legacy): the pre-R5 auto template wrote the
    result word into the route column; route in {success, fail,
    completed, deployed, done} -> legacy_auto, otherwise legacy_task
    (the "ok" ambiguity is documented: classified as task, the honesty
    lives in the data-quality section)
  - 13-14 fields (stray pipe, the 27.11/28.11 incident class) -> corrupt
  - <11 fields -> short
  - no date-led field -> not a data row (skipped, not counted)

Task metrics (1-4, 7, 11) run over task-like rows (task + legacy_task)
with valid integer iter/rework; rows with broken numerics are counted
in data_quality.invalid_numeric, never silently dropped.

Median: standard (the mean of the two middle order values for even n).
P95: nearest-rank (ceil(0.95*n)-th order value, ascending) — the
documented convention of the compiler; the audit's "P95 5/6" numbers
are comparable.

Usage:
  python3 skill_metrics.py [--window 7]... [--as-of YYYY-MM-DD] [--json]
                           [--vault-root PATH]
"""

import argparse
import json
import math
import os
import re
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
from datetime import date, timedelta
from pathlib import Path

_VAULT_ROOT = str(Path(__file__).resolve().parents[2])

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ARCHIVE_VAR_RE = re.compile(r"^telemetry_archive_\d{4}\d{2}\.md$")
# The CTX budget SSoT mirrors rules_probe.CTX_BUDGET (the validator of
# record); mirrored here so the compiler stays dependency-light and the
# test battery can run on a synthetic vault without the health_grid
# import tree. Drift is guarded by the live smoke test + the audit.
CTX_BUDGET = {
    "WORK": ("min", "work"),
    "STRATEGIC": ("work", "full"),
    "SYSTEM": ("min", "work", "compressed"),
}
LEGACY_AUTO_ROUTES = ("success", "fail", "completed", "deployed", "done")
FACADE_PREFIXES = ("sys.", "mcp.")
CLASSES = ("task", "auto", "auto_facade", "legacy_task", "legacy_auto",
           "corrupt", "short")
TASK_LIKE = ("task", "legacy_task")
TARGETS = {
    "m1_first_pass": ("ge", 0.70),
    "m2_routing": ("ge", 0.90),
    "m3_context_eff": ("ge", 0.80),
    "m4_reuse": ("ge", 0.40),
    "m7_iterations": ("le_median", 1.5),
    "m11_target_mix": ("ge", 0.60),
}
LIVE_REL = os.path.join("and_os", "lib", "skills", "telemetry.md")
PROMO_REL = os.path.join("and_os", "var", "knowledge_promotion.jsonl")
DECISIONS_REL = os.path.join("and_os", "lib", "skills", "decisions.md")
ADR_REL = os.path.join("Nero", "profile", "my", "decision_log.md")
DECISION_HEAD_RE = re.compile(r"^##\s+(D-\d{4}-\d{2}-\d{2}-\d{2})\b", re.M)
ADR_HEAD_RE = re.compile(r"^###\s+((?:AND-)?ADR-\d+)\b", re.M)
DECISION_ID_RE = re.compile(r"(D-\d{4}-\d{2}-\d{2}-\d{2}|(?:AND-)?ADR-\d+)")


def parse_row(line):
    """Parse one journal line. Returns a field dict or None when the
    line is not a data row (no date-led field). Strips, no validation."""
    if not line.startswith("- "):
        return None
    fields = [p.strip() for p in line[2:].split("|")]
    if not fields or not DATE_RE.match(fields[0]):
        return None
    return {"line": line.rstrip("\n"), "n": len(fields), "f": fields}


def classify_row(line):
    """Classify one journal line (module docstring = the SSoT rule)."""
    row = parse_row(line)
    if row is None:
        return None
    n, f = row["n"], row["f"]
    # f[0]=date, f[1]=mode, f[2]=skill, f[3]=task, f[4]=route, f[5]=ctx
    skill = f[2] if n > 2 else ""
    if n < 11:
        return "short"
    if n > 12:
        return "corrupt"
    if skill.startswith(FACADE_PREFIXES):
        return "auto_facade"
    if n == 12:
        kind = f[11]
        if kind == "task":
            return "task"
        if kind == "invoke":
            return "auto"
        return "corrupt"
    # n == 11: the pre-contract generation
    if f[4] in LEGACY_AUTO_ROUTES:
        return "legacy_auto"
    return "legacy_task"


def journal_sources(vault_root):
    """(source, path) pairs: live first, then the var archives, then the
    legacy skills/ archives — the dedup priority follows this order."""
    root = Path(vault_root)
    live = root / LIVE_REL
    if live.is_file():
        yield "live", str(live)
    var_dir = root / "and_os" / "var"
    if var_dir.is_dir():
        for p in sorted(var_dir.iterdir()):
            if p.is_file() and ARCHIVE_VAR_RE.match(p.name):
                yield "archive_var", str(p)
    skills_dir = root / "and_os" / "lib" / "skills"
    if skills_dir.is_dir():
        for p in sorted(skills_dir.iterdir()):
            if p.is_file() and ARCHIVE_VAR_RE.match(p.name):
                yield "archive_legacy", str(p)


def collect(vault_root):
    """Join live + archives, dedup by exact line. Returns
    (rows: list of (class, date_str, fields), data_quality: dict)."""
    seen = set()
    rows = []
    source_counts = {"live": 0, "archive_var": 0, "archive_legacy": 0}
    total = 0
    for source, path in journal_sources(vault_root):
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                row = parse_row(line)
                if row is None:
                    continue
                total += 1
                source_counts[source] += 1
                key = row["line"]
                if key in seen:
                    continue
                seen.add(key)
                cls = classify_row(row["line"])
                rows.append((cls, row["f"][0], row["f"]))
    unique = len(rows)
    by_class = {c: 0 for c in CLASSES}
    corrupt_samples = []
    for cls, _date, _f in rows:
        by_class[cls] += 1
        if cls == "corrupt" and len(corrupt_samples) < 5:
            corrupt_samples.append(_f[0] + " | " + " | ".join(_f[1:6]))
    dates = sorted({d for _c, d, _f in rows})
    gap_days = []
    if dates:
        present = set(dates)
        span_start = date.fromisoformat(dates[0])
        span_end = date.fromisoformat(dates[-1])
        cur = span_start
        while cur <= span_end and len(gap_days) < 10:
            iso = cur.isoformat()
            if iso not in present:
                gap_days.append(iso)
            cur += timedelta(days=1)
    data_quality = {
        "total_rows": total,
        "unique_rows": unique,
        "duplicates_removed": total - unique,
        "by_class": by_class,
        "corrupt_samples": corrupt_samples,
        "gap_days": gap_days,
        "source_counts": source_counts,
        "date_span": [dates[0], dates[-1]] if dates else None,
        "invalid_numeric": 0,
    }
    return rows, data_quality


def _load_promotions(vault_root):
    """The promotion log entries (metric #5 source). A malformed line
    is data damage and raises (zero silent exceptions)."""
    path = os.path.join(vault_root, PROMO_REL)
    if not os.path.isfile(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict) or \
                        not DATE_RE.match(str(entry.get("date", ""))):
                    raise ValueError("missing/invalid date")
            except (json.JSONDecodeError, ValueError) as err:
                raise ValueError(
                    "knowledge_promotion.jsonl line %d is malformed: %s"
                    % (line_no, err))
            out.append(entry)
    return out


def _parse_registries(vault_root):
    """M6 source: the decision entries of both registries. An entry =
    {id, active, sup_refs}; a sup line (any line mentioning
    "supersedes" inside the entry block) carries the re-discussion
    references (the 03.12 M6 convention, SPEC §D)."""
    entries = []
    specs = (
        (DECISIONS_REL, DECISION_HEAD_RE,
         lambda block: bool(re.search(r"\*\*Status:\*\*\s*ACTIVE\b", block, re.I))),
        # the ADR status label is Cyrillic by the house format; composed
        # from code points so this source stays EN (Rule #3, P5 gate)
        (ADR_REL, ADR_HEAD_RE,
         lambda block: bool(re.search(
             r"\*\*\u0421\u0442\u0430\u0442\u0443\u0441:\*\*[^\n]*ACCEPTED\b", block))),
    )
    for rel, head_re, active_test in specs:
        path = os.path.join(vault_root, rel)
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        matches = list(head_re.finditer(text))
        for i, match in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            block = text[match.start():end]
            refs = set()
            for line in block.splitlines():
                if "supersedes" in line.lower():
                    refs.update(DECISION_ID_RE.findall(line))
            refs.discard(match.group(1))
            entries.append({"id": match.group(1), "active": active_test(block),
                            "sup_refs": refs})
    return entries


def _compute_m6(entries):
    active = [e for e in entries if e["active"]]
    referenced = set()
    for e in entries:
        referenced.update(e["sup_refs"])
    re_disc = sorted(e["id"] for e in active if e["id"] in referenced)
    value = (len(active) - len(re_disc)) / len(active) if active else None
    return {"value": value,
            "detail": {"active_total": len(active),
                       "re_discussed": len(re_disc),
                       "re_discussed_ids": re_disc,
                       "active_ids": sorted(e["id"] for e in active),
                       "note": "architectural (n<10)" if len(active) < 10 else ""}}


def in_window(date_str, as_of, window):
    d = date.fromisoformat(date_str)
    start = date.fromisoformat(as_of) - timedelta(days=window - 1)
    return start <= d <= date.fromisoformat(as_of)


def _median(values):
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return float(s[mid])
    return (s[mid - 1] + s[mid]) / 2.0


def _p95(values):
    s = sorted(values)
    rank = max(1, math.ceil(0.95 * len(s)))
    return s[rank - 1]


def _metrics_for(rows_in_window):
    """Compute the journal metrics over task-like rows. `rows_in_window`
    = list of (cls, date, fields). Returns (window_result, bad_numeric)."""
    tasks = []
    bad_numeric = 0
    for cls, _date, f in rows_in_window:
        if cls not in TASK_LIKE:
            continue
        try:
            it = int(f[6])
            rw = int(f[7])
            if it < 1:
                raise ValueError
        except (ValueError, IndexError):
            bad_numeric += 1
            continue
        tasks.append({"route": f[4], "ctx": f[5], "iter": it, "rework": rw,
                      "result": f[8], "mode": f[1]})
    # m4b recall events (10.12 W-SYSTEM-HARDENING m4-metric): the r4
    # Pre-flight Recall hook logs each recall as an invoke-type row
    # (skill="memory", task="Pre-flight recall"). Counted over ALL rows
    # (recall is an invoke, not a task-type row) — this is the MEASURABLE
    # knowledge-reuse signal; m4 (task result=="reused") stays as-is
    # (test-pinned, an uninstrumented task-outcome field — see the m4 note).
    recall_events = sum(
        1 for _cls, _d, f in rows_in_window
        if len(f) > 3 and f[2] == "memory" and f[3] == "Pre-flight recall")
    n = len(tasks)
    if n == 0:
        return {
            "task_count": 0,
            "m1_first_pass": None, "m2_routing": None,
            "m2_routing_detail": {"ok": 0, "manual": 0, "missed": 0, "other": 0},
            "m3_context_eff": None, "m4_reuse": None,
            "m4b_recall_events": recall_events,
            "m7_iterations": {"mean": None, "median": None, "p95": None},
            "m11_target_mix": None,
        }, bad_numeric

    routes = [t["route"] for t in tasks]
    detail = {
        "ok": routes.count("ok"), "manual": routes.count("manual"),
        "missed": routes.count("missed"),
        "other": sum(1 for r in routes if r not in ("ok", "manual", "missed")),
    }
    budget_rows = [t for t in tasks if t["mode"] in CTX_BUDGET]
    adequate = sum(1 for t in budget_rows if t["ctx"] in CTX_BUDGET[t["mode"]])
    iters = [t["iter"] for t in tasks]
    return {
        "task_count": n,
        "m1_first_pass": sum(1 for t in tasks if t["rework"] == 0) / n,
        "m2_routing": detail["ok"] / n,
        "m2_routing_detail": detail,
        "m3_context_eff": (adequate / len(budget_rows)) if budget_rows else None,
        # m4 (10.12 W-SYSTEM-HARDENING A1, documented): counts task-type rows
        # with result=="reused" — a TASK-LEVEL reuse-outcome signal NO workflow
        # writes (subjective: "did this task reuse knowledge?"), so m4 reads ~0%
        # on real data. A DEAD-FIELD artifact, NOT "reuse is not happening": the
        # real reuse mechanism is the dev_flow r4 Pre-flight Recall hook, whose
        # recalls are counted by m4b below. Redefining m4 itself would break
        # test_m1_m4_rework_and_reused (semantics pinned) — so recall is measured
        # as the separate m4b metric.
        "m4_reuse": sum(1 for t in tasks if t["result"] == "reused") / n,
        # m4b (10.12 W-SYSTEM-HARDENING): recall events — the MEASURABLE
        # knowledge-reuse signal (the r4 hook logs each Pre-flight recall as an
        # invoke-type skill="memory" row; counted over ALL rows in _metrics_for).
        # This is the "proper recall metric" the m4 dead-field note deferred —
        # now realized as a separate metric, m4 (test-pinned) untouched.
        "m4b_recall_events": recall_events,
        "m7_iterations": {
            "mean": sum(iters) / n,
            "median": _median(iters),
            "p95": _p95(iters),
        },
        "m11_target_mix": sum(
            1 for t in tasks if t["mode"] in ("WORK", "STRATEGIC")) / n,
    }, bad_numeric


def compute(vault_root, windows=(7, 14, 30), as_of=None):
    """The full computation. as_of=None means today (the report must
    pass --as-of explicitly for reproducibility)."""
    if as_of is None:
        as_of = date.today().isoformat()
    rows, data_quality = collect(vault_root)
    promotions = _load_promotions(vault_root)
    result = {"as_of": as_of, "windows": {}}
    for w in sorted(windows):
        in_w = [(c, d, f) for c, d, f in rows if in_window(d, as_of, w)]
        window_result, bad_numeric = _metrics_for(in_w)
        promo_in = [e for e in promotions if in_window(e["date"], as_of, w)]
        n_tasks = window_result["task_count"]
        window_result["m5_promotion"] = {
            "promotions": len(promo_in),
            "rate": (len(promo_in) / n_tasks) if n_tasks else None,
        }
        result["windows"]["%dd" % w] = window_result
        data_quality["invalid_numeric"] += bad_numeric
    # M6: the decision registries are not windowed (the re-discussion
    # signal is the supersedes link, the registry is the full period)
    result["m6_decision_reuse"] = _compute_m6(_parse_registries(vault_root))
    # K(+) cross-check (the 03.12 rule: the canonical proof of a K(+)
    # journal marker is a promotion-log entry) — advisory, full period
    k_plus_tasks = [f[3] for c, _d, f in rows
                    if c in TASK_LIKE and len(f) > 9 and f[9] == "+"]
    promo_tasks = {e.get("task") for e in promotions if e.get("task")}
    unbacked = [t for t in k_plus_tasks if t not in promo_tasks]
    data_quality["k_plus"] = {
        "k_plus_rows": len(k_plus_tasks),
        # capped: the unbacked list can carry the FULL task descriptions
        # of legacy K(+) rows (100+ entries x ~1 KB) — the report must
        # not swallow the context window
        "k_plus_unbacked_count": len(unbacked),
        "k_plus_unbacked_samples": [t[:80] for t in unbacked[:5]],
        "promotions_without_kplus": sorted(
            t for t in promo_tasks if t not in set(k_plus_tasks))[:10],
    }
    result["data_quality"] = data_quality
    return result


def _status(value, target):
    if value is None:
        return "n/a"
    kind, bound = target
    if kind == "ge":
        ok = value >= bound
    else:  # le_median
        ok = value <= bound
    return "PASS" if ok else "FAIL"


def render_human(result):
    out = []
    out.append("skill_metrics — as_of %s" % result["as_of"])
    for wname in sorted(result["windows"], key=lambda s: int(s[:-1])):
        w = result["windows"][wname]
        out.append("")
        out.append("window %s (task rows: %d)" % (wname, w["task_count"]))
        rows = [
            ("M1 first-pass", w["m1_first_pass"], TARGETS["m1_first_pass"], "%.1f%%"),
            ("M2 routing", w["m2_routing"], TARGETS["m2_routing"], "%.1f%%"),
            ("M3 context eff", w["m3_context_eff"], TARGETS["m3_context_eff"], "%.1f%%"),
            ("M4 reuse", w["m4_reuse"], TARGETS["m4_reuse"], "%.1f%%"),
            ("M11 target mix", w["m11_target_mix"], TARGETS["m11_target_mix"], "%.1f%%"),
        ]
        for label, value, target, fmt in rows:
            text = ("n/a" if value is None else fmt % (value * 100))
            out.append("  %-15s %8s  (target %s)  %s"
                       % (label, text, target[1], _status(value, target)))
        m7 = w["m7_iterations"]
        m7t = "n/a" if m7["mean"] is None else \
            "mean %.2f / median %g / p95 %g" % (m7["mean"], m7["median"], m7["p95"])
        out.append("  %-15s %s (median target <= 1.5)" % ("M7 iterations", m7t))
        m5 = w["m5_promotion"]
        m5t = ("n/a" if m5["rate"] is None else
               "%d promotions, rate %.1f%%" % (m5["promotions"], m5["rate"] * 100))
        out.append("  %-15s %s (target: growth from 0)" % ("M5 promotion", m5t))
        d = w["m2_routing_detail"]
        out.append("  routing detail: ok %d / manual %d / missed %d / other %d"
                   % (d["ok"], d["manual"], d["missed"], d["other"]))
    m6 = result["m6_decision_reuse"]
    m6t = "n/a" if m6["value"] is None else "%.1f%%" % (m6["value"] * 100)
    d6 = m6["detail"]
    out.append("")
    out.append("M6 decision reuse: %s (active %d, re-discussed %d)%s"
               % (m6t, d6["active_total"], d6["re_discussed"],
                  (" — " + d6["note"]) if d6["note"] else ""))
    kq = result["data_quality"]["k_plus"]
    out.append("K(+) cross-check: %d rows / %d unbacked (samples %d) / %d log-only tasks"
               % (kq["k_plus_rows"], kq["k_plus_unbacked_count"],
                  len(kq["k_plus_unbacked_samples"]),
                  len(kq["promotions_without_kplus"])))
    dq = result["data_quality"]
    out.append("")
    out.append("data quality: total %d / unique %d (dups removed %d)"
               % (dq["total_rows"], dq["unique_rows"], dq["duplicates_removed"]))
    out.append("  by class: %s" % ", ".join(
        "%s %d" % (k, v) for k, v in dq["by_class"].items() if v))
    if dq["corrupt_samples"]:
        out.append("  corrupt samples: " + "; ".join(dq["corrupt_samples"]))
    if dq["gap_days"]:
        out.append("  gap days (first 10): " + ", ".join(dq["gap_days"]))
    out.append("  span: %s | sources: %s | invalid_numeric: %d"
               % (dq["date_span"], dq["source_counts"], dq["invalid_numeric"]))
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(
        description="The deterministic 7-vector skill-metrics compiler (read-only)")
    parser.add_argument("--window", dest="windows", action="append", type=int,
                        choices=(7, 14, 30), default=None,
                        help="7/14/30 (repeatable; default: all three)")
    parser.add_argument("--as-of", dest="as_of", default=None,
                        help="the window end date YYYY-MM-DD (default: today; "
                             "pass it explicitly for reproducible baselines)")
    parser.add_argument("--json", action="store_true", help="the JSON output")
    parser.add_argument("--vault-root", default=_VAULT_ROOT,
                        help="the vault root (default: the repo this script lives in)")
    args = parser.parse_args()
    windows = tuple(args.windows) if args.windows else (7, 14, 30)
    try:
        result = compute(args.vault_root, windows=windows, as_of=args.as_of)
    except (OSError, ValueError) as err:
        sys.stderr.write("[skill_metrics] ERROR: %s\n" % err)
        return 1
    if args.json:
        print(json.dumps(result, sort_keys=True, indent=1, ensure_ascii=False))
    else:
        print(render_human(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
