#!/usr/bin/env python3
"""
telemetry_logger.py — telemetry journal writer (Rule #11, IPC Bus).

Appends validated records to and_os/lib/skills/telemetry.md without
loading the whole file into the LLM context.

Canonical task row (11 fields, contract: system-audit/references/metrics.md):
  - DATE | MODE | skill | task | route(ok|manual|missed|unrecorded) | ctx | iter | rework | result(new|reused|unrecorded) | K(+|-) | D(+|-)

Auto-invocation rows (CLI invocations, not significant tasks) carry one
extra trailing field:
  ... | invoke
and are excluded from the task metrics (metrics 1-4, 7, 11) by the
system-audit pipeline.

The task description must not contain '|' — the journal's field
delimiter; a raw pipe shifts the row's columns and corrupts the
downstream metrics (audit 28.11, F3). build_row rejects it with a
ValueError before any file I/O.

Legacy alias values for --result (success, fail, completed, deployed,
done, ok) normalize to "new" and force the invoke marker, so the
pre-R5 auto callers (sys_cli auto_log_telemetry, closed_loop
telemetry_guard) keep working unchanged (Audit R5, decision R1,
2026-11-16: the old template hardcoded iter/rework/result/K and put
the result text into the route column).

Usage:
  python3 telemetry_logger.py --task "Task name" --mode SYSTEM --skill "system-audit" \
      --ctx work --route ok --result new --k + --d -
"""

import argparse
import fcntl
import json
import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
from datetime import datetime
from pathlib import Path

_vroot = str(Path(__file__).resolve().parents[2])
if _vroot not in sys.path:
    sys.path.insert(0, _vroot)
from and_os.lib.core.vault_safe_io import VaultSafeIOError, vault_safe_write

VAULT_ROOT = _vroot
TELEMETRY_PATH = os.path.join(VAULT_ROOT, "and_os", "lib", "skills", "telemetry.md")
LOCK_PATH = os.path.join(VAULT_ROOT, "and_os", "var", "locks", "telemetry.lock")
# 03.12 W-FIX3 (the operator GO): the journal is a bounded channel and the WRITER
# enforces the bound. At COMPACT_AT entries the declared telemetry_compact
# engine archives the oldest (KEEP_N 300 -> monthly archive,
# move-never-delete) before the row is appended, so the suite-level growth
# gate (test_data_growth_limits_1711: <= 700) can no longer be tripped by
# wave activity (03.12 measured inflow ~450 entries/day of parallel waves
# ran the 300-entry post-compaction journal into the 700 cap within a
# session). Headroom: 700 - 650 = 50 rows (~10 min of daemon inflow). The
# monthly cron (day 3) stays the secondary sweep.
COMPACT_AT = 650


def _auto_compact(content: str) -> str:
    """W-FIX3 (03.12): writer-side enforcement of the bounded journal channel.

    When the live entry count reaches COMPACT_AT, run the declared
    telemetry_compact engine (KEEP_N 300 -> monthly archive,
    move-never-delete) and return the refreshed journal content. The
    call happens under the caller's flock, so the engine's atomic
    journal rewrite and the subsequent row insert cannot interleave
    with another writer.

    Never raises: a missing or failing compaction engine degrades to
    append-with-warning on stderr - the suite-level growth gate
    (test_data_growth_limits_1711) then catches the overflow, so the
    degradation cannot stay silent.
    """
    bin_dir = os.path.dirname(os.path.abspath(__file__))
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    try:
        import telemetry_compact as _tc
    except ImportError as err:
        sys.stderr.write(
            "[telemetry_logger] notice: auto-compaction unavailable (%s); "
            "appending without compaction\n" % err)
        return content
    entries = sum(1 for line in content.splitlines()
                  if _tc.ENTRY_RE.match(line))
    if entries < COMPACT_AT:
        return content
    try:
        res = _tc.compact(VAULT_ROOT, keep_n=_tc.DEFAULT_KEEP_N, dry_run=False)
        rel = _tc.retain_archives(
            os.path.join(VAULT_ROOT, _tc.ARCHIVE_DIR_REL),
            retain_months=_tc.ARCHIVE_RETAIN_MONTHS, dry_run=False)
        if res.get("compacted"):
            sys.stderr.write(
                "[telemetry_logger] auto-compact: %s entries -> %s "
                "(kept %s)\n" % (res["archived"], res["archive_path"],
                                 res["kept"]))
        for err in rel.get("errors", []):
            sys.stderr.write(
                "[telemetry_logger] auto-compact relocation: %s\n" % err)
        return Path(TELEMETRY_PATH).read_text(encoding="utf-8")
    except (OSError, ValueError) as err:
        sys.stderr.write(
            "[telemetry_logger] warning: auto-compaction failed (%s); "
            "appending anyway (the growth gate will catch the overflow)\n"
            % err)
        return content
FOOTER = "[[and_os/lib/skills/CONTEXT|← Наверх]]"
# Canonical footer is path-qualified (audit 17.11 stage B): a bare
# '[[CONTEXT|...]]' is ambiguous in the graph (63 CONTEXT.md files share
# the name) and renders as an unresolved link in Obsidian. The legacy
# bare variant is still recognized so a journal that predates this change
# is migrated to the canonical form on the next append.
_FOOTER_VARIANTS = (FOOTER, "[[CONTEXT|← Наверх]]")

MODES = ("QUICK", "WORK", "STRATEGIC", "SYSTEM")
CTX_LEVELS = ("min", "work", "full", "compressed")
# The mode<->ctx budget. SSoT: rules.md Rule #11 (the mode budget table),
# mirrored by the kernel validator (and_os/lib/health_grid/rules_probe.py:
# CTX_BUDGET) - test_telemetry_contract_1811 pins the mirror in sync.
# QUICK is absent on purpose: rules.md says QUICK «не логируется», so the
# appender applies no ctx restriction to it (kernel behavior mirrored).
# 03.12 W-FIX2 (the operator GO): the appender enforces its own contract on the
# WRITER side. The L594 episode (03.12, the parallel AUDIT-HR-STUDIO wave)
# wrote a SYSTEM line with ctx='full' that the suite-level validator
# (test_telemetry_journal_integrity_2711) only caught at gate time - the
# relabel was the operator's decision, documented in the 03.12 audit report.
CTX_BUDGET = {
    "WORK": {"min", "work"},
    "STRATEGIC": {"work", "full"},
    "SYSTEM": {"min", "work", "compressed"},
}
# 'unrecorded' sentinel (Stage-2 telemetry-honesty fix, 12.12): the old
# defaults route='ok' / result='new' were OPTIMISTIC ASSUMPTIONS, not
# measurements — the live journal degenerated to 423/423 route=ok and
# 423/423 result=new (the F1 deeper form: effectiveness fields filled with
# defaults, so reuse / route-miss were UNMEASURABLE). When the agent does
# not explicitly assess, the field now records 'unrecorded' (honest) instead
# of a fake-green default. D/K keep '-' (an honest under-claim, not fake
# green). Effectiveness metrics count only explicitly-assessed values.
ROUTES = ("ok", "manual", "missed", "unrecorded")
RESULTS = ("new", "reused", "unrecorded")
FLAGS = ("+", "-")
KINDS = ("task", "invoke")
LEGACY_RESULTS = {"success", "fail", "completed", "deployed", "done", "ok"}
# 18.11 R8 (F8): pre-contract journals wrote result text into the route
# column (4 345 of 6 325 historical rows carry route="success"). The
# routing information those rows actually had was "the router picked the
# primary skill" — the documented meaning of "ok". Normalize on the way
# in (build_row) and offer the same mapping as a journal migration.
LEGACY_ROUTES = {"success": "ok", "route(ok)": "ok", "route=ok": "ok"}


def _normalize_result(result: str, kind):
    """Map pre-R5 legacy result values onto the documented enum.

    Legacy auto callers pass free-form status text ('success', ...);
    such rows are invocation rows, never task rows.

    W-CORPUS-FIX-1211: task-row contract hardening — the journal contract is
    12 fields and a kind-less task row is off-contract (audit 29.11; the CLI
    path already defaults kind='task'). The Python API path previously let
    kind=None fall through to an 11-field row (caught live by the Ring 2
    Rules-Corpus validator on 10.12). Default it here so the writer can
    NEVER emit an off-contract row, regardless of call path.
    """
    if result in RESULTS:
        return result, (kind if kind is not None else "task")
    if result in LEGACY_RESULTS:
        return "new", ("invoke" if kind is None else kind)
    raise ValueError(
        "invalid --result %r: expected one of %s (legacy aliases: %s)"
        % (result, ", ".join(RESULTS), ", ".join(sorted(LEGACY_RESULTS)))
    )


def normalize_route(route: str) -> str:
    """Map pre-contract route spellings onto the ok/manual/missed enum.

    ok = the router picked the right primary skill autonomously;
    manual = the user named or corrected the skill;
    missed = a domain skill was needed but never loaded (recall miss,
    decision D-2026-11-24-01, F1).
    """
    return LEGACY_ROUTES.get(route, route)


def normalize_journal_rows(content: str) -> tuple:
    """Migrate a journal to the route enum, column by column.

    Only touches the route field (column 5) of data rows whose value is
    exactly a known legacy spelling. Corrupted rows (shifted columns) and
    the YYYY-MM-DD format example are left byte-identical.

    Returns (new_content, changed_rows).
    """
    out = []
    changed = 0
    for line in content.splitlines():
        if line.startswith("- ") and line.count(" | ") >= 9:
            head, sep, rest = line[2:].partition(" | ")
            if head[0:4].isdigit():  # a data row (date first), not the example
                parts = rest.split(" | ")
                if len(parts) >= 4 and parts[3] in LEGACY_ROUTES:
                    parts[3] = LEGACY_ROUTES[parts[3]]
                    # NB: the leading "- " is the list bullet, not a column.
                    line = f"- {head} | " + " | ".join(parts)
                    changed += 1
        out.append(line)
    return "\n".join(out) + ("\n" if content.endswith("\n") else ""), changed


def build_row(task, mode, skill, ctx, route, iter_n, rework, result, k, d, kind) -> str:
    route = normalize_route(route)
    if "|" in task:
        # ' | ' is the journal's field delimiter: a raw pipe in the task
        # description shifts the row's columns and makes it unparseable
        # by the downstream metrics (audit 28.11, F3: 345/2090 corrupted
        # rows in the 30-day window). Reject loudly at validation time.
        raise ValueError(
            "task must not contain '|' (the journal field delimiter) — "
            "reword the description or use ';' instead (audit 28.11, F3)")
    if mode not in MODES:
        raise ValueError("invalid mode %r" % mode)
    if ctx not in CTX_LEVELS:
        raise ValueError("invalid ctx %r" % ctx)
    # 03.12 W-FIX2 (the operator GO): the mode<->ctx budget check on the writer
    # side (the suite-level validator stays the backstop - this makes a
    # violating line impossible to write through the canonical appender).
    allowed = CTX_BUDGET.get(mode)
    if allowed is not None and ctx not in allowed:
        raise ValueError(
            "ctx %r is outside the %s budget %s (Rule #11) - relabel the "
            "mode (e.g. a full-context task is STRATEGIC, not SYSTEM) or "
            "the ctx" % (ctx, mode, sorted(allowed)))
    if route not in ROUTES:
        raise ValueError("invalid route %r" % route)
    if k not in FLAGS or d not in FLAGS:
        raise ValueError("K/D must be '+' or '-'")
    if kind not in (None, *KINDS):
        raise ValueError("invalid kind %r" % kind)
    if iter_n < 1 or rework < 0:
        raise ValueError("iter >= 1 and rework >= 0 required")
    line = (
        f"- {datetime.now():%Y-%m-%d} | {mode} | {skill} | {task} | {route} | {ctx}"
        f" | {iter_n} | {rework} | {result} | {k} | {d}"
    )
    if kind is not None:
        line += f" | {kind}"
    return line + "\n"


def _insert_row(content: str, row: str) -> str:
    """Insert a validated row before the footer (17.11 hardening).

    Self-heals rows a pre-fix appender left below the footer: the
    orphaned '- ' lines are moved back above the canonical footer, and
    a fully-qualified footer variant is normalized to the canonical
    form. Fails closed on any unexpected non-row content after the
    footer (never corrupts the journal silently).
    """
    for variant in _FOOTER_VARIANTS:
        if variant not in content:
            continue
        head, tail = content.rsplit(variant, 1)
        tail_lines = [l for l in tail.splitlines() if l.strip()]
        orphans = [l for l in tail_lines if l.startswith("- ")]
        junk = [l for l in tail_lines if not l.startswith("- ")]
        if junk:
            raise ValueError(
                "unexpected content after the telemetry footer: %r" % junk[:3])
        healed = head + "".join(l + "\n" for l in orphans)
        return healed + row + FOOTER + "\n"
    # No footer at all: append at the end; the live-journal shape test
    # flags the missing footer, so the loss cannot stay silent.
    return content + row


def log_telemetry(task, mode, skill, ctx="min", route="ok", iter_n=1, rework=0,
                  result="new", k="-", d="-", kind=None) -> str:
    """Validate, append and persist one telemetry row. Returns the row.

    Raises ValueError on schema violation, VaultSafeIOError on a failed
    safe write, OSError on I/O failure. Never swallows errors.
    """
    result, kind = _normalize_result(result, kind)
    row = build_row(task, mode, skill, ctx, route, iter_n, rework, result, k, d, kind)

    # Exclusive flock around the read-modify-write: concurrent CLI
    # invocations must not lose each other's rows (same pattern as
    # vfs/context_projector.py owner lock).
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    with open(LOCK_PATH, "w") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            content = Path(TELEMETRY_PATH).read_text(encoding="utf-8")
            # W-FIX3: the writer enforces the channel bound before the
            # row goes in (never blocks the append itself).
            content = _auto_compact(content)
            new_content = _insert_row(content, row)
            vault_safe_write(TELEMETRY_PATH, new_content, validate=True)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description="Telemetry journal writer (Rule #11)")
    parser.add_argument("--task", type=str, required=True, help="The task description")
    parser.add_argument("--mode", type=str, choices=MODES, default="WORK")
    parser.add_argument("--skill", type=str, required=True, help="The primary skill / module used")
    parser.add_argument("--ctx", type=str, choices=CTX_LEVELS, default="min")
    parser.add_argument("--route", type=str, default="unrecorded",
                        help="ok = the router picked the right primary skill autonomously; "
                             "manual = the user named or corrected the skill; "
                             "missed = a domain skill was needed but never loaded (recall miss); "
                             "unrecorded = NOT assessed (the honest default — say ok/manual/missed "
                             "explicitly when you DO assess; legacy success/route=ok normalize to ok)")
    parser.add_argument("--iter", dest="iter_n", type=int, default=1)
    parser.add_argument("--rework", type=int, default=0)
    parser.add_argument("--result", type=str, default="unrecorded", help="new | reused | unrecorded (the honest default is unrecorded = NOT assessed; say new/reused explicitly when you DO assess; legacy aliases map to an invoke row)")
    parser.add_argument("--k", type=str, choices=FLAGS, default="-",
                        help="+ only when knowledge was actually promoted")
    parser.add_argument("--d", type=str, choices=FLAGS, default="-",
                        help="+ only when a decision-log entry was created")
    parser.add_argument("--kind", type=str, choices=KINDS, default="task",
                        help="task | invoke (legacy --result values force invoke; "
                             "CLI default is task - the journal contract is 12 "
                             "fields, audit 29.11: a kind-less task row is "
                             "off-contract)")
    args = parser.parse_args()

    try:
        row = log_telemetry(
            task=args.task, mode=args.mode, skill=args.skill, ctx=args.ctx,
            route=args.route, iter_n=args.iter_n, rework=args.rework,
            result=args.result, k=args.k, d=args.d, kind=args.kind,
        )
    except (ValueError, VaultSafeIOError, OSError) as err:
        sys.stderr.write(f"[telemetry_logger] ERROR: {err}\n")
        return 1

    print(json.dumps({"status": "SUCCESS", "logged_entry": row.strip()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
