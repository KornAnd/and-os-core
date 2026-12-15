#!/usr/bin/env python3
"""
session_error_miner.py — full-history error miner over OpenCode sessions.
25.11 (GO the operator): deep comprehensive audit, stage 0 — problem pool.

Mines the OpenCode session store (SQLite, mode=ro) for every error signal
recorded in the selected sessions' FULL history (not a time window):

  1. user_report   — user messages containing error-report / correction
                     phrasing (RU+EN); the highest-value signal (a defect
                     observed by a human, Rule #61 provenance).
  2. tool_error    — tool parts with state.status == "error" (primary),
                     plus completed tools whose output carries a hard
                     error marker (non-zero exit surfaced in text).
  3. agent_incident — assistant text declaring an incident / defect /
                     rollback / regression.

Signals are merged into INCIDENTS: same session, 30-min window, similar
key (tool + first path-like token) — one debugging burst = one incident,
so the pool is deduplicated at incident granularity, not line granularity.

Each incident is coarsely classified into audit groups (G1..G9); the
grouping is a keyword prior for human curation, not a verdict.

Read-only contract: the DB is opened mode=ro; the only write is the JSON
output file (Rule #72 channel: session_error_pool, registered in
etc/var_retention.json before the first write).

Usage:
  session_error_miner.py [--db PATH] [--sessions ID [ID ...] | --top N]
                         [--out FILE] [--window-min 30] [--max-signal-chars 240]
"""

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime

DEFAULT_DB = os.path.expanduser("~/.local/share/opencode/opencode.db")
DEFAULT_OUT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "var", "session_error_pool.json")
MAX_OUTPUT_BYTES = 1 * 1024 * 1024  # Rule #72 class size police

# --- signal detectors (explicit, documented — no magic) -------------------

# User error-report / correction phrasing. Specificity-ordered: the FIRST
# match wins for the signal label (most specific first).
USER_REPORT_PATTERNS = (
    (r"\bошибк\w+", "error_report"),
    (r"\bне (работает|работает|запускается|найдено|находится|получается)\b", "not_working"),
    (r"\b(брак|сломан\w*|сломал\w*|послан\w*)\b", "broken"),
    (r"\b(откат\w*|откати\w*|rollback)\b", "rollback"),
    (r"\b(почини|исправ\w*|почему (не|опять|снова))\b", "fix_request"),
    (r"\b(опять|снова|всё равно|всe равно)\b", "repeat_failure"),
    (r"\b(красн\w+|RED|DEFECT|дефект)\b", "red_defect"),
    (r"\b(не тот|не то|неверн\w*|неправильн\w*)\b", "wrong_result"),
    (r"\b(error|it'?s wrong|no, that|still (fails|broken|red))\b", "error_report"),
)

# Hard error markers in tool OUTPUT (secondary signal: the tool completed
# but the payload carries a failure).
TOOL_OUTPUT_MARKERS = (
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"\bFAILED\b"),
    re.compile(r"permission\.rejected"),
    re.compile(r"\bAssertionError\b"),
    re.compile(r"No such file or directory"),
    re.compile(r"ModuleNotFoundError"),
    re.compile(r"exit(\s*code)?[:=]?\s*[1-9]"),
    re.compile(r"\bDEFECTS?\b"),
)

# Assistant text incident declarations: (pattern, label) tuples.
AGENT_INCIDENT_PATTERNS = (
    (r"\bINCIDENT\b", "incident"),
    (r"\b(regression|регресс\w+)\b", "regression"),
    (r"\b(откат\w*|rollback)\b", "rollback"),
    (r"\b(дефект|DEFECT)\b", "defect"),
    (r"\b(красн\w+|gone RED|стало RED)\b", "red"),
)

# Audit groups (coarse prior for human curation; primary = first hit in
# this priority order; all hits are kept in "groups").
AUDIT_GROUPS = (
    ("G9_USER_OBSERVED", r"user observed|user_report"),
    ("G1_GATE_TEST", r"pytest|FAILED|quick_verify|assertion|test_|RED|гейт|gate"),
    ("G6_SECURITY", r"permission\.rejected|R4|deny|secret|keychain|read-deny|leak"),
    ("G2_FS_DATA", r"symlink|No such file|permission denied|\.space|webdav|trash|disk|ENOSPC|corrupt"),
    ("G3_PROCESS_SERVICE", r"supervisor|cron|daemon|port|socket|PID|comfyui|blender|kill|stuck|hang"),
    ("G4_SSOT_DRIFT", r"rules|counter|manifest|index|link|orphan|stale|drift|registry|SSoT"),
    ("G7_EXTERNAL", r"telemetry_sync|ftrack|weeek|safari|yandex|apple health|ios|quick action"),
    ("G5_AGENT_QUALITY", r"re-read|reread|context|loop|2-attempt|token|session|checkpoint"),
    ("G8_DATA_CHANNEL", r"var_retention|inbox|cache|journal|telemetry|retention"),
    # G10 (10.12 W-SYSTEM-HARDENING D1): the dominant G0 true-error bucket —
    # Python runtime exceptions/tracebacks from tool output (the 218
    # Traceback + TypeError/ModuleNotFound/... incidents). Placed LAST so the
    # specific groups (G1 test-failure tracebacks, G2 FS FileNotFound, ...)
    # win first; G10 catches the residual pure code-runtime errors that were
    # G0_UNCLASSIFIED (the 23% blind spot).
    ("G10_CODE_RUNTIME", r"Traceback|AttributeError|TypeError|ModuleNotFoundError|ImportError|KeyError|ValueError|IndexError|NameError|FileNotFoundError|ZeroDivisionError|RecursionError|SyntaxError|IndentationError|RuntimeError|StopIteration"),
)


def _first_match(text, patterns):
    """Returns the label of the first matching pattern, or None."""
    for pat, label in patterns:
        if re.search(pat, text, re.IGNORECASE):
            return label
    return None


def _iter_messages(con, session_id):
    """Yields (seq, ts_ms, db_type, data_dict) in seq order."""
    cur = con.execute(
        "SELECT seq, time_created, type, data FROM session_message "
        "WHERE session_id = ? ORDER BY seq", (session_id,))
    for seq, ts, mtype, raw in cur:
        try:
            yield seq, ts, mtype, json.loads(raw)
        except ValueError:
            # unparseable row: counted, surfaced in the summary, not fatal
            yield seq, ts, mtype, {"_parse_error": True}


def _tool_output_text(part):
    """Concatenates the textual payload of a tool part's state."""
    state = part.get("state") or {}
    out = state.get("output")
    if isinstance(out, str):
        return out
    parts = []
    for item in state.get("content", []):
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(item["text"])
    err = state.get("error")
    if isinstance(err, str):
        parts.append(err)
    return "\n".join(parts)


def _path_token(text, limit=80):
    """First path-like token (for the burst similarity key)."""
    m = re.search(r"[\w./~-]*/[\w./~\- ]{3,}", text[:400])
    return m.group(0)[:limit] if m else ""


def mine_session(con, session_id, window_min):
    """Returns (signals, incident_count, parse_errors) for one session."""
    signals = []
    parse_errors = 0
    for seq, ts, mtype, data in _iter_messages(con, session_id):
        if data.get("_parse_error"):
            parse_errors += 1
            continue
        date = datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d")
        if mtype == "user":
            text = data.get("text") or ""
            label = _first_match(text, USER_REPORT_PATTERNS)
            if label:
                signals.append({
                    "session": session_id, "seq": seq, "ts": ts,
                    "date": date, "kind": "user_report", "label": label,
                    "signal": text.strip()[:240],
                    "path": _path_token(text),
                })
        elif mtype == "assistant":
            for part in data.get("content", []):
                if not isinstance(part, dict):
                    continue
                if part.get("type") != "tool":
                    continue
                state = part.get("state") or {}
                status = state.get("status", "")
                name = part.get("name", "?")
                out = _tool_output_text(part)
                if status == "error":
                    snippet = (out or json.dumps(state, ensure_ascii=False))[:240]
                    signals.append({
                        "session": session_id, "seq": seq, "ts": ts,
                        "date": date, "kind": "tool_error",
                        "label": "tool_error", "tool": name,
                        "signal": snippet, "path": _path_token(out or snippet),
                    })
                    continue
                # Content-echo tools: read/skill payloads are FILE/SKILL
                # CONTENT — markers inside (source code with "FAILED",
                # status tables, docs) are scanner artifacts, not errors
                # (25.11 first run: 120 + 19 false signals). Their
                # failures surface as state.status == "error" above.
                if name in ("read", "skill"):
                    continue
                for rx in TOOL_OUTPUT_MARKERS:
                    if rx.search(out):
                        signals.append({
                            "session": session_id, "seq": seq, "ts": ts,
                            "date": date, "kind": "tool_output_error",
                            "label": rx.pattern[:40], "tool": name,
                            "signal": out.strip()[:240],
                            "path": _path_token(out),
                        })
                        break
            text = "".join(
                p.get("text", "") for p in data.get("content", [])
                if isinstance(p, dict) and p.get("type") == "text")
            label = _first_match(text, AGENT_INCIDENT_PATTERNS)
            if label:
                signals.append({
                    "session": session_id, "seq": seq, "ts": ts,
                    "date": date, "kind": "agent_incident", "label": label,
                    "signal": text.strip()[:240], "path": _path_token(text),
                })
    return signals, parse_errors


def _burst_key(sig):
    return (sig.get("tool", sig["kind"]), sig.get("path", "")[:48])


def _in_window(sig, current, window_min):
    """True when the signal falls within the burst window after the last
    merged signal (wall clock; a burst is one debugging session)."""
    return (sig["ts"] - current["_last_ts"]) <= window_min * 60 * 1000


def aggregate_incidents(signals, window_min):
    """Greedy time-window merge: one debugging burst = one incident."""
    signals = sorted(signals, key=lambda s: (s["session"], s["seq"]))
    incidents = []
    current = None
    for sig in signals:
        if (current is not None
                and sig["session"] == current["session"]
                and _in_window(sig, current, window_min)
                and _burst_key(sig) == _burst_key(current["_first"])):
            current["n_signals"] += 1
            current["seq_end"] = sig["seq"]
            current["_last_ts"] = sig["ts"]
            if sig["kind"] == "user_report":
                current["user_reported"] = True
                current["user_signal"] = sig["signal"]
            continue
        if current is not None:
            incidents.append(current)
        current = {
            "session": sig["session"], "date": sig["date"],
            "seq_start": sig["seq"], "seq_end": sig["seq"],
            "n_signals": 1, "kinds": Counter({sig["kind"]}),
            "tools": Counter({sig.get("tool", "text")}),
            "primary": {k: sig[k] for k in ("kind", "label", "signal")},
            "user_reported": sig["kind"] == "user_report",
            "user_signal": sig["signal"] if sig["kind"] == "user_report" else None,
            "path": sig.get("path", ""),
            "_first": sig, "_last_ts": sig["ts"],
        }
    if current is not None:
        incidents.append(current)
    for inc in incidents:
        inc.pop("_first", None)
        inc.pop("_last_ts", None)
        inc["kinds"] = dict(inc["kinds"])
        inc["tools"] = dict(inc["tools"])
    return incidents


def classify(incident):
    """Coarse audit-group prior over the incident's combined text."""
    blob = " ".join([
        incident.get("primary", {}).get("signal", ""),
        incident.get("user_signal") or "",
        incident.get("path", ""),
        " ".join(incident.get("tools", {})),
    ])
    groups = ["G9_USER_OBSERVED"] if incident.get("user_reported") else []
    for gid, rx in AUDIT_GROUPS:
        if gid == "G9_USER_OBSERVED":
            continue
        if re.search(rx, blob, re.IGNORECASE):
            groups.append(gid)
    # D1 residual (10.12 W-SYSTEM-HARDENING): an agent_incident-primary
    # incident that matched NO error group is the agent's OWN declared
    # text (AGENT_INCIDENT_PATTERNS over-flags narration: "audit complete",
    # "phase3 warnings", plans) — a distinct category from a tool/gate/FS
    # error. Reclassify it out of G0 so G0 = true unclassified TOOL errors.
    # agent_incidents WITH an error-group match (e.g. text citing TypeError
    # -> G10) keep that group (groups non-empty here, fallback does not fire).
    if not groups and incident.get("primary", {}).get("kind") == "agent_incident":
        groups = ["G_AGENT_REPORT"]
    incident["groups"] = groups or ["G0_UNCLASSIFIED"]
    incident["primary_group"] = incident["groups"][0]
    return incident


def _path_root(path, depth=2):
    """First N segments of a path token (signature clustering key)."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    return "/".join(parts[:depth]) if len(parts) >= 2 else path


def digest(result):
    """Human curation digest over the mined pool (markdown).

    Sections:
      A. user-reported signals (the gold tier, verbatim, ordered)
      B. tool-error signatures: unique (kind, tool, path root) clusters
      C. daily heatmap: (session, day) -> incident counts by kind
      D. incidents with concrete paths (named files/subsystems)
    """
    incidents = result["incidents"]
    lines = []
    add = lines.append
    add("# Session Error Pool — Digest")
    add("")
    add(f"generated: {result['generated']} | db: {result['db']}")
    add(f"sessions: {[s[-10:] for s in result['sessions']]}")
    c = result["counts"]
    add(f"signals={c['signals']} incidents={c['incidents']} "
        f"user_reported={c['user_reported_incidents']}")
    add("")
    add("## A. User-reported signals (gold tier, verbatim)")
    for sig in [s for s in result["signals"] if s["kind"] == "user_report"]:
        add(f"- `{sig['date']}` [{sig['label']}] ({sig['session'][-10:]}: "
            f"seq{sig['seq']}): {sig['signal']}")
    add("")
    add("## B. Tool-error signatures (kind + tool + path root)")
    clusters = {}
    for sig in result["signals"]:
        if sig["kind"] not in ("tool_error", "tool_output_error"):
            continue
        key = (sig["kind"], sig.get("tool", "?"), _path_root(sig.get("path", "")))
        cl = clusters.setdefault(key, {
            "n": 0, "first": sig["date"], "last": sig["date"], "sample": ""})
        cl["n"] += 1
        cl["first"] = min(cl["first"], sig["date"])
        cl["last"] = max(cl["last"], sig["date"])
        if len(sig["signal"]) > len(cl["sample"]):
            cl["sample"] = sig["signal"][:200]
    for key, cl in sorted(clusters.items(), key=lambda kv: -kv[1]["n"]):
        add(f"- **{cl['n']:4d}** | {key[0]} | tool=`{key[1]}` | "
            f"`{key[2] or '(no path)'}` | {cl['first']}..{cl['last']}")
        add(f"    - sample: {cl['sample']}")
    add("")
    add("## C. Daily heatmap (session x day -> incidents by kind)")
    daily = {}
    for inc in incidents:
        key = (inc["session"][-10:], inc["date"])
        day = daily.setdefault(key, Counter())
        day["total"] += inc["n_signals"]
        for kind in inc["kinds"]:
            day[kind] += inc["kinds"][kind]
    for (sess, day), cnt in sorted(daily.items(), key=lambda kv: kv[0]):
        parts = [f"{k}={v}" for k, v in sorted(cnt.items())]
        add(f"- `{day}` {sess}: {', '.join(parts)}")
    add("")
    add("## D. Incidents with concrete paths (named targets)")
    for inc in incidents:
        if not inc.get("path"):
            continue
        flag = " [USER]" if inc.get("user_reported") else ""
        add(f"- `{inc['date']}` {inc['session'][-10:]}{flag} "
            f"x{inc['n_signals']} {inc['primary_group']} | "
            f"`{inc['path']}` | {inc['primary'].get('signal', '')[:160]}")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--sessions", nargs="*", default=None)
    ap.add_argument("--top", type=int, default=None)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--digest-out", default=None)
    ap.add_argument("--window-min", type=int, default=30)
    args = ap.parse_args()

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    if args.sessions:
        sessions = args.sessions
    elif args.top:
        cur = con.execute(
            "SELECT id FROM session_v2 ORDER BY time_updated DESC LIMIT ?",
            (args.top,))
        sessions = [r[0] for r in cur.fetchall()]
    else:
        print("error: pass --sessions ID... or --top N", file=sys.stderr)
        return 2

    all_signals = []
    parse_errors = 0
    for sid in sessions:
        sigs, pe = mine_session(con, sid, args.window_min)
        all_signals.extend(sigs)
        parse_errors += pe
    con.close()

    incidents = [classify(i) for i in aggregate_incidents(all_signals, args.window_min)]
    result = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "db": args.db,
        "sessions": sessions,
        "counts": {
            "signals": len(all_signals),
            "incidents": len(incidents),
            "parse_errors": parse_errors,
            "signals_by_kind": dict(Counter(s["kind"] for s in all_signals)),
            "incidents_by_primary_group": dict(Counter(
                i["primary_group"] for i in incidents)),
            "user_reported_incidents": sum(
                1 for i in incidents if i["user_reported"]),
        },
        "incidents": incidents,
        "signals": all_signals,
    }
    # digest from the COMPLETE pool (truncation below is JSON-only)
    digest_text = digest(result) if args.digest_out else None
    payload = json.dumps(result, ensure_ascii=False, indent=1)
    if len(payload.encode("utf-8")) > MAX_OUTPUT_BYTES:
        # size police (Rule #72 class): incidents are the curation unit;
        # truncate the raw signal list, never the incidents
        result["signals"] = all_signals[:2000]
        result["counts"]["signals_truncated"] = True
        payload = json.dumps(result, ensure_ascii=False, indent=1)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(payload)
    if args.digest_out and digest_text is not None:
        with open(args.digest_out, "w", encoding="utf-8") as fh:
            fh.write(digest_text)
    c = result["counts"]
    print(f"signals={c['signals']} incidents={c['incidents']} "
          f"parse_errors={c['parse_errors']} "
          f"user_reported={c['user_reported_incidents']}")
    print("by_kind:", c["signals_by_kind"])
    print("by_group:", c["incidents_by_primary_group"])
    print(f"out: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
