"""
routing_roi.py — Router ROI logging and reporting (T2, guide-analysis 22.11).

Measures the quality of skill routing: every routing decision (which skill
was invoked and what the outcome was) is logged as a privacy-preserving
JSONL row; a 31-day report aggregates misroute classes so a recurring bad
route (like the P1-1 research-subagent incident of 22.11) becomes a named
fix candidate instead of folklore.

Channel: and_os/var/routing_roi.jsonl (Rule #72: registered in
etc/var_retention.json BEFORE the first write; writer-side rotation).

Rows: {"ts": iso, "skill": str, "outcome": "success"|"redone"|"misroute",
       "note": str (<=200 chars), "session": str (last 8 chars, optional)}

Deterministic, read-only in report mode; the writer appends one row per
call and rotates before append (2000 lines / 2 MB) the same way the
memory dream audit trail does.
"""

import json
import os
import sys
import time

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

HERE = os.path.dirname(os.path.abspath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
LOG_PATH = os.path.join(VAULT_ROOT, "and_os", "var", "routing_roi.jsonl")

# Rule #72 limits (declared in etc/var_retention.json, channel routing_roi).
MAX_LINES = 2000
MAX_BYTES = 2 * 1024 * 1024

OUTCOMES = ("success", "redone", "misroute")
NOTE_MAX = 200


def _rotate(log_path, reserve_bytes=0):
    """Writer-side rotation: trim the oldest lines before the append so the
    channel can never grow past its declared limits. `reserve_bytes` is the
    size of the incoming row, so the post-append total stays within limits."""
    if not os.path.exists(log_path):
        return 0
    try:
        with open(log_path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
        cur = sum(len(l.encode("utf-8")) for l in lines)
        if len(lines) < MAX_LINES and cur + reserve_bytes <= MAX_BYTES:
            return 0
        dropped = 0
        while lines and (
            len(lines) >= MAX_LINES
            or cur + reserve_bytes > MAX_BYTES
        ):
            cur -= len(lines[0].encode("utf-8"))
            lines.pop(0)
            dropped += 1
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        return dropped
    except OSError:
        # A rotation failure must not lose the row: fall through and let the
        # append try; the next call retries the rotation.
        return 0


def log_decision(skill, outcome, note="", session=None):
    """Appends one routing decision row. Returns the written row."""
    skill = str(skill or "").strip()
    outcome = str(outcome or "").strip()
    if not skill:
        raise ValueError("skill is required")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
    note = str(note or "").strip()[:NOTE_MAX]
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "skill": skill,
        "outcome": outcome,
        "note": note,
    }
    if session:
        row["session"] = str(session)[-8:]
    line = json.dumps(row, ensure_ascii=False) + "\n"
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    _rotate(LOG_PATH, reserve_bytes=len(line.encode("utf-8")))
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(line)
    return row


def _read_rows():
    if not os.path.exists(LOG_PATH):
        return []
    rows = []
    with open(LOG_PATH, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("skill") and row.get("outcome") in OUTCOMES:
                rows.append(row)
    return rows


def report(days=31):
    """Aggregates the last N days: totals, per-skill, misroute classes."""
    cutoff = time.time() - days * 86400
    rows = _read_rows()
    window = []
    for row in rows:
        # A row without a parseable timestamp is kept (a valid row must not
        # vanish from the quality report just because the window cannot
        # place it); only dated rows are subject to the window cut.
        try:
            ts = time.mktime(time.strptime(row["ts"][:19], "%Y-%m-%dT%H:%M:%S"))
        except (ValueError, KeyError):
            ts = time.time()
        if ts >= cutoff:
            window.append((ts, row))
    by_skill = {}
    by_outcome = {"success": 0, "redone": 0, "misroute": 0}
    misroutes = []
    for _ts, row in window:
        by_outcome[row["outcome"]] += 1
        s = by_skill.setdefault(row["skill"], {"total": 0, "success": 0, "redone": 0, "misroute": 0})
        s["total"] += 1
        s[row["outcome"]] += 1
        if row["outcome"] == "misroute":
            misroutes.append({"skill": row["skill"], "note": row.get("note", ""), "ts": row["ts"]})
    # Misroute classes: same skill with the same note prefix (<=40 chars)
    # repeated 2+ times = a systematic route, not a one-off.
    classes = {}
    for m in misroutes:
        key = (m["skill"], m["note"][:40])
        classes.setdefault(key, {"skill": m["skill"], "class": m["note"][:40], "count": 0})
        classes[key]["count"] += 1
    repeated = sorted(
        (c for c in classes.values() if c["count"] >= 2),
        key=lambda c: (-c["count"], c["skill"]),
    )
    return {
        "window_days": days,
        "total": len(window),
        "by_outcome": by_outcome,
        "by_skill": dict(sorted(by_skill.items(), key=lambda kv: (-kv[1]["total"], kv[0]))),
        "misroute_classes": repeated,
        "misroute_examples": misroutes[:5],
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Router ROI logging and reporting (T2)")
    sub = parser.add_subparsers(dest="mode", required=True)
    p_log = sub.add_parser("log", help="log one routing decision")
    p_log.add_argument("--skill", required=True)
    p_log.add_argument("--outcome", choices=OUTCOMES, required=True)
    p_log.add_argument("--note", default="")
    p_log.add_argument("--session", default=None, help="session id (last 8 chars are stored)")
    p_rep = sub.add_parser("report", help="31-day routing quality report")
    p_rep.add_argument("--days", type=int, default=31)
    args = parser.parse_args()
    if args.mode == "log":
        row = log_decision(args.skill, args.outcome, args.note, args.session)
        print(json.dumps(row, ensure_ascii=False))
    else:
        print(json.dumps(report(args.days), ensure_ascii=False, indent=2))
