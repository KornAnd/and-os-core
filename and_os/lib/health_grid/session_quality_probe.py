"""
session_quality_probe.py — Ring 2.10: Session Quality Signals (T3).
Part of the Health Grid (and_os/lib/health_grid/).

Read-only measurement of "context gaps" in agent sessions (guide-analysis
T3, observability.md "Reading for quality, not just quantity"). Reads the
OpenCode session store (SQLite, mode=ro) across BOTH storage generations:

  V1: `part` rows (data JSON, tool names: bash/read/edit/write)
  V2: `session_message` rows (data.content[] blocks, tool names:
      shell/read/edit/write)

over a 30-day window and computes four deterministic signals:
  (a) same file read 3+ times in ONE session   -> context not where expected
  (a2) same file read >5 times in ONE session (25.11, GO the operator)
       -> context-DRIFT RISK: the re-read tier with an attached remediation
       action (code_line_index show/build for modules, doc_line_index or
       split for docs) — the measured drift becomes actionable, not just
       advisory (S3 of the 25.11 architecture plan)
  (b) same command signature failing in 2+ DISTINCT sessions
                                                   -> stale path/binary in a skill
  (b2) same command signature failing 2+ times in ONE session (23.11,
       Rule #75 enforcement S5) -> repeat-attempt loop candidate
  (c) file edited 5+ times in the window       -> conventions undocumented
  (d) and_os/ mutated in a session with NO full run_tests.py run in that
      session (12.12 full-suite cleanup lesson) -> closeout coverage gap:
      a subset run was reported as if it were the suite, while the real
      full suite held failures the subset never touched (T12 item 5)

Advisory by contract (same class as Ring 2.9 adherence_probe): the signals
are candidates for a new skill/rule/section, never defects. issues_count
stays 0; an absent/corrupt store is a skip with a warning.

Signal (b2) is the machine detection surface for Rule #75 (2-attempt
loop breaker): a command signature repeating its failure inside one
session is the silent retry loop the rule forbids; the probe surfaces
it, the dev_flow gate (exit 43) enforces the stop.

Privacy by design (guide T4 principle): command text is reduced to a
signature (head + first arg + arg count); any token of 24+ characters in
the signature is redacted. File paths are not secrets and are reported
as-is (vault-relative where possible).
"""

import json
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict

from and_os.lib.health_grid import BaseProbeResult

DEFAULT_DB = os.path.expanduser("~/.local/share/opencode/opencode.db")
WINDOW_DAYS = 30
REREAD_THRESHOLD = 3      # per session: advisory context-gap tier
REREAD_DRIFT_THRESHOLD = 5  # per session: >5 re-reads = drift risk (S3, 25.11)
CODE_INDEX_REL = os.path.join("and_os", "etc", "code_line_index.json")
CODE_LINE_THRESHOLD = 300   # must match code_line_index.LINE_THRESHOLD
FAIL_SESSION_THRESHOLD = 2  # distinct sessions
INTRA_SESSION_FAIL_THRESHOLD = 2  # same signature, one session (Rule #75, 23.11)
HOT_EDIT_THRESHOLD = 5    # per window
TOP_N = 5

# User decisions, not failures (permission rejections / aborts).
NON_FAILURE_ERROR_RE = re.compile(r"(?i)reject|abort|cancel|interrupt")
# Long opaque tokens must never surface in the report.
REDACT_RE = re.compile(r"[A-Za-z0-9+/_=\-]{24,}")

SHELL_TOOLS = {"bash", "shell"}
EDIT_TOOLS = {"edit", "write", "patch"}


def _redact(value):
    return REDACT_RE.sub("<REDACTED>", str(value))


def _command_signature(command):
    """(head, first_arg, n_args) from a raw command string, redacted."""
    tokens = str(command or "").split()
    if not tokens:
        return None
    head = _redact(tokens[0])
    first_arg = _redact(tokens[1]) if len(tokens) > 1 else ""
    return head, first_arg, len(tokens) - 1


RUN_TESTS_SCRIPT = "run_tests.py"
# Pipeline separators: everything after the first one is shell syntax.
_SHELL_PIPE_RE = re.compile(r"[|;&]")
# Redirections (2>&1, >file, <file) are shell syntax, not test targets.
_REDIRECT_RE = re.compile(r"\d?>&\d|\d?>|\d?<")


def _suite_run_kind(command):
    """'full' | 'targeted' | None — classify a run_tests.py invocation.

    'full' = the canonical whole-suite runner invoked with no argument
    after the script path (redirections/pipes are shell syntax, not
    targets); 'targeted' = any non-flag token follows the script (a test
    path/file/node, or a value flag like -k). None = the command does not
    invoke run_tests.py at all. Advisory surface only: a command that
    merely MENTIONS the script (grep/echo) counts as a run — the signal
    is a closeout-coverage probe, not an audit log.
    """
    if not command or RUN_TESTS_SCRIPT not in str(command):
        return None
    tail = str(command).split(RUN_TESTS_SCRIPT, 1)[1]
    tail = _SHELL_PIPE_RE.split(tail)[0]
    tail = _REDIRECT_RE.sub(" ", tail)
    for tok in tail.split():
        tok = tok.strip("\"'")
        if tok and not tok.startswith("-"):
            return "targeted"
    return "full"


def _normalize_name(tool):
    t = str(tool or "").lower()
    if t in SHELL_TOOLS:
        return "shell"
    if t in EDIT_TOOLS:
        return "edit"
    return t


def _load_json(data, stats):
    """Parses a stored JSON payload; corrupt rows are counted, never silent."""
    try:
        return json.loads(data)
    except (ValueError, TypeError):
        stats["corrupt_rows"] += 1
        return None


def _iter_tool_calls(con, cutoff_ms, stats):
    """Yields (session_id, ts_ms, tool, input, status, error) from both
    storage generations present in the store, newest window only.

    `stats` records store anomalies (query errors, corrupt rows) so a
    partial read always surfaces in the report instead of passing silently.
    A generation whose table does not exist is simply not read: that is the
    expected shape of single-generation stores, not an anomaly."""
    tables = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master"
        " WHERE type = 'table' AND name IN ('part', 'session_message')")}

    if "part" in tables:
        try:
            rows = con.execute(
                "SELECT session_id, time_created, data FROM part"
                " WHERE time_created >= ?"
                " AND json_extract(data, '$.type') = 'tool'",
                (cutoff_ms,)).fetchall()
        except sqlite3.Error as err:
            rows = []
            stats["query_errors"].append(f"part: {err}")
        for session_id, ts, data in rows:
            p = _load_json(data, stats)
            if not isinstance(p, dict):
                continue
            st = p.get("state") if isinstance(p.get("state"), dict) else {}
            yield session_id, ts, _normalize_name(p.get("tool")), \
                st.get("input") if isinstance(st.get("input"), dict) else {}, \
                st.get("status"), st.get("error")

    if "session_message" in tables:
        try:
            rows = con.execute(
                "SELECT session_id, time_created, data FROM session_message"
                " WHERE time_created >= ?",
                (cutoff_ms,)).fetchall()
        except sqlite3.Error as err:
            rows = []
            stats["query_errors"].append(f"session_message: {err}")
        for session_id, ts, data in rows:
            m = _load_json(data, stats)
            if not isinstance(m, dict):
                continue
            content = m.get("content")
            if not isinstance(content, list):
                continue
            for blk in content:
                if not isinstance(blk, dict) or blk.get("type") != "tool":
                    continue
                st = blk.get("state") if isinstance(blk.get("state"), dict) else {}
                yield session_id, ts, _normalize_name(blk.get("name")), \
                    st.get("input") if isinstance(st.get("input"), dict) else {}, \
                    st.get("status"), st.get("error")


def _rel(vault_root, path):
    try:
        ap = os.path.abspath(os.path.expanduser(path))
    except (TypeError, ValueError):
        return path
    if ap.startswith(vault_root + os.sep):
        return os.path.relpath(ap, vault_root)
    return ap


def _reindex_action(vault_root, rel_path):
    """Remediation command for a context-drift re-read (S3, 25.11).

    The drift tier is actionable by contract: every candidate carries the
    exact next step (read the symbol map instead of the file, build the
    index for a new module, or shrink the file).

    R7 (W-PATH-AUDIT-1211, GO 11.12): files OUTSIDE the vault index zone
    (the 231x re-read evidence class: a 6058-line pulsar script) cannot
    be auto-indexed — the vault indexers are zone-bound by Rule #71.
    For them the action is a BLOCKING directive: offset reads only
    (read start/end), never a whole-file re-read; a persistent drift on
    such a file is a request to its owner project to ship a symbol map.
    """
    # _rel() returns an absolute path for out-of-vault files and a
    # vault-relative path for in-vault ones — that is the zone test.
    if os.path.isabs(rel_path):
        return ("BLOCKING (R7): file is outside the vault index zone and "
                "cannot be indexed here — read by offset only (read "
                "start/end), never whole-file; for persistent drift, ask "
                "the owning project to ship a symbol map beside the module")
    if rel_path.endswith(".py"):
        index_path = os.path.join(vault_root, CODE_INDEX_REL)
        indexed = False
        try:
            with open(index_path, "r", encoding="utf-8") as fh:
                indexed = rel_path in json.load(fh).get("files", {})
        except (OSError, ValueError):
            indexed = False
        if indexed:
            return ("module is in the code index — read the map, not the "
                    f"file: and_os/.venv/bin/python3 and_os/bin/"
                    f"code_line_index.py show {rel_path}")
        try:
            with open(os.path.join(vault_root, rel_path), "r",
                      encoding="utf-8") as fh:
                n_lines = sum(1 for _ in fh)
        except OSError:
            return ("module not readable at probe time — rebuild the code "
                    "index: and_os/.venv/bin/python3 and_os/bin/"
                    "code_line_index.py build")
        if n_lines > CODE_LINE_THRESHOLD:
            return (f"module ({n_lines} lines) is over the code-index "
                    "threshold but unindexed: and_os/.venv/bin/python3 "
                    f"and_os/bin/code_line_index.py build; then show {rel_path}")
        return (f"module ({n_lines} lines) is under the {CODE_LINE_THRESHOLD}-line "
                "threshold: split the module or re-read only the target "
                "lines (read start/end)")
    return ("doc: ensure doc_line_index coverage (and_os/.venv/bin/python3 "
            "and_os/bin/doc_line_index.py build) or split the file below "
            "the context-drift size")


def _collect(vault_root, db_path, days):
    """Returns the report details dict for a readable store."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        # connect is lazy: validate NOW so a corrupt file raises here
        # (propagates to the caller's skip path) and not inside the
        # per-table try/excepts of _iter_tool_calls.
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        con.close()
        raise
    cutoff_ms = int((time.time() - days * 86400) * 1000)
    total = 0
    rereads = Counter()
    fails = defaultdict(lambda: {"fails": 0, "sessions": set()})
    intra_fails = Counter()  # (sig, session_id) -> count  (Rule #75, 23.11)
    edits = Counter()
    # (d) per-session closeout coverage (T12 item 5, 12.12 lesson):
    # and_os edits vs full/targeted run_tests.py invocations.
    suite = defaultdict(lambda: {"edits": 0, "full": 0, "targeted": 0})
    stats = {"query_errors": [], "corrupt_rows": 0}
    try:
        for session_id, _ts, tool, inp, status, error in \
                _iter_tool_calls(con, cutoff_ms, stats):
            total += 1
            if tool == "read":
                path = inp.get("path")
                if path:
                    rereads[(session_id, path)] += 1
            elif tool == "shell":
                command = inp.get("command")
                if command:
                    kind = _suite_run_kind(command)
                    if kind:
                        suite[session_id][kind] += 1
                if status == "error" and command:
                    if error and NON_FAILURE_ERROR_RE.search(str(error)):
                        continue  # user decision, not a failure
                    sig = _command_signature(command)
                    if sig:
                        fails[sig]["fails"] += 1
                        fails[sig]["sessions"].add(session_id)
                        intra_fails[(sig, session_id)] += 1
            elif tool == "edit":
                path = inp.get("path")
                if path:
                    edits[path] += 1
                    rel = _rel(vault_root, path)
                    if rel == "and_os" or \
                            rel.startswith("and_os" + os.sep):
                        suite[session_id]["edits"] += 1
    finally:
        con.close()

    reread_cands = sorted(
        ({"session": str(s)[-8:], "path": _rel(vault_root, p), "count": n}
         for (s, p), n in rereads.items() if n >= REREAD_THRESHOLD),
        key=lambda c: (-c["count"], c["path"]))[:TOP_N]
    # (a2) drift tier: strictly more than REREAD_DRIFT_THRESHOLD re-reads
    # in one session — every candidate carries its remediation action.
    drift_cands = sorted(
        ({"session": str(s)[-8:], "path": _rel(vault_root, p), "count": n,
          "action": _reindex_action(vault_root, _rel(vault_root, p))}
          for (s, p), n in rereads.items()
          if n > REREAD_DRIFT_THRESHOLD),
        key=lambda c: (-c["count"], c["path"]))[:TOP_N]
    fail_cands = sorted(
        ({"head": h, "first_arg": fa, "n_args": na,
          "fails": v["fails"], "sessions": len(v["sessions"])}
         for (h, fa, na), v in fails.items()
         if v["sessions"] and len(v["sessions"]) >= FAIL_SESSION_THRESHOLD
         and v["fails"] >= 2),
        key=lambda c: (-c["sessions"], -c["fails"], c["head"]))[:TOP_N]
    # (b2) Rule #75 loop signal: the same signature failing 2+ times inside
    # ONE session — the silent retry loop the 2-attempt breaker forbids.
    loop_cands = sorted(
        ({"head": sig[0], "first_arg": sig[1], "n_args": sig[2],
          "session": str(s)[-8:], "fails": n}
          for (sig, s), n in intra_fails.items()
          if n >= INTRA_SESSION_FAIL_THRESHOLD),
        key=lambda c: (-c["fails"], c["head"], c["session"]))[:TOP_N]
    hot_cands = sorted(
        ({"path": _rel(vault_root, p), "count": n}
         for p, n in edits.items() if n >= HOT_EDIT_THRESHOLD),
        key=lambda c: (-c["count"], c["path"]))[:TOP_N]
    # (d) closeout coverage gap (T12 item 5): and_os mutated in-session but
    # the FULL suite never ran in that session. Targeted runs are reported
    # as context — the 12.12 pattern was "subset green reported as suite
    # green" while the full suite held 28 failures.
    suite_cands = sorted(
        ({"session": str(s)[-8:], "and_os_edits": v["edits"],
          "targeted_runs": v["targeted"],
          "action": "run the FULL suite before closeout: and_os/.venv/bin/"
                    "python3 -B and_os/bin/run_tests.py (a subset run is "
                    "not closeout evidence — T12 item 5)"}
         for s, v in suite.items() if v["edits"] and not v["full"]),
        key=lambda c: (-c["and_os_edits"], c["session"]))[:TOP_N]

    return {
        "db": db_path,
        "window_days": days,
        "parts_in_window": total,
        "reread_candidates": reread_cands,
        "reread_drift_candidates": drift_cands,
        "failed_command_candidates": fail_cands,
        "intra_session_loop_candidates": loop_cands,
        "hot_edit_candidates": hot_cands,
        "suite_coverage_candidates": suite_cands,
        "store_anomalies": stats,
    }


class SessionQualityProbe:
    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True,
            db_path: str = None, days: int = WINDOW_DAYS) -> BaseProbeResult:
        result = BaseProbeResult(
            name="Ring 2.10: Session Quality Signals (T3)", ring=2)
        db = db_path or DEFAULT_DB
        if not os.path.exists(db):
            result.warnings.append(
                "OpenCode session store not present; session quality unmeasured")
            result.details["skipped"] = "no session store"
            result.details["parts_in_window"] = 0
            return result
        try:
            details = _collect(vault_root, db, days)
        except (sqlite3.Error, OSError) as err:
            result.warnings.append(
                f"session store unreadable ({err}); session quality unmeasured")
            result.details["skipped"] = f"unreadable store: {err}"
            result.details["parts_in_window"] = 0
            return result

        result.details.update(details)
        for key, label in (
                ("reread_candidates", "file re-read 3+ times in a session"),
                ("reread_drift_candidates",
                 "CONTEXT-DRIFT RISK: re-read >5 times in one session "
                 "(remediation action attached)"),
                ("failed_command_candidates",
                 "same command failing across sessions (stale path/binary)"),
                ("intra_session_loop_candidates",
                  "same command failing 2+ times in ONE session (Rule #75 loop)"),
                ("hot_edit_candidates", "high edit frequency (undocumented conventions)"),
                ("suite_coverage_candidates",
                  "and_os/ mutation with no full-suite run in-session "
                  "(T12 closeout coverage gap)"),
        ):
            cands = details[key]
            if cands:
                shown = ", ".join(
                    json.dumps(c, ensure_ascii=False) for c in cands[:3])
                result.warnings.append(
                    f"{len(cands)} context-gap candidate(s): {label}: {shown}")
        # Advisory contract: the measured quantity is reported, never counted
        # as a defect (prescribed response = new skill/rule/section, not gate).
        result.issues_count = 0
        return result
