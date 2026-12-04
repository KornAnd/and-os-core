#!/usr/bin/env python3
"""
deadman_check — D-11 independent supervisor watchdog (25.11 deep audit, s7).

HEARTBEAT was a liveness marker with NO consumer ("deadman on paper"):
the 24.11 40+ minute hang went undetected. This script is the consumer —
and it is INDEPENDENT on purpose: it shares no code with the supervisor
it watches (a watchdog that imports the watched module dies with it).

Checks:
  1. Liveness — connect to the supervisor IPC socket, send STATUS; a JSON
     response carrying a "supervisor" key within the timeout = alive.
  2. Freshness — the supervisor persists supervisor_state.json every 30s
     (STATE_WRITE_INTERVAL_SEC); a state file older than --state-max-age
     means the main loop is HUNG (process alive, loop dead).
  3. Intervention — on failure: an alarm line to the deadman log + a
     `launchctl kickstart -k` respawn of the supervisor (the documented
     deploy procedure; resident listeners survive and are re-adopted by
     the new supervisor, D-12). A cooldown (default 3600s) prevents a
     kickstart storm when the supervisor is legitimately down.

Run by launchd every 300s (com.and_os.deadman, StartInterval).
Rule #72 channel: deadman_state (~/.and_os/var/deadman_state.json, written
on intervention only); the alarm log rides the ~/.and_os/logs/* channel.

Exit codes: 0 = HEALTHY (no side effects), 1 = intervention performed or
cooldown-active skip, 2 = intervention FAILED.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
USER_AND_OS = os.path.expanduser("~/.and_os")
SOCK_PATH = os.path.join(USER_AND_OS, "var", "run", "supervisor.sock")
STATE_PATH = os.path.join(USER_AND_OS, "var", "supervisor_state.json")
LOG_PATH = os.path.join(USER_AND_OS, "logs", "deadman.log")
DEADMAN_STATE = os.path.join(USER_AND_OS, "var", "deadman_state.json")
SUPERVISOR_LABEL = "com.and_os.core_supervisor"
DEFAULT_COOLDOWN_SEC = 3600
# 12x the 30s persist interval: a healthy supervisor rewrites the state
# file far more often than this; a hung loop stops rewriting it.
DEFAULT_STATE_MAX_AGE_SEC = 6 * 60


def check_liveness(sock_path: str, socket_timeout: float = 5.0):
    """Probe the supervisor IPC socket. Returns (ok, reason).

    A supervisor is alive when STATUS returns JSON with a "supervisor"
    key within the timeout. The read loop parses incrementally so the
    probe works whether or not the server closes the connection after
    the reply (D-07 framing evolution must not break the watchdog).
    """
    if not os.path.exists(sock_path):
        return False, f"socket missing: {sock_path}"
    payload = None
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(socket_timeout)
        s.connect(sock_path)
        s.sendall(b"STATUS")
        buf = b""
        while True:
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            try:
                payload = json.loads(buf.decode("utf-8"))
                break
            except ValueError:
                if len(buf) > 65536:
                    break
        s.close()
    except (OSError, socket.timeout) as err:
        return False, f"socket probe failed: {err}"
    if payload is None:
        return False, "no JSON response from the supervisor socket"
    if not isinstance(payload, dict) or "supervisor" not in payload:
        return False, "STATUS response has no 'supervisor' key"
    return True, "alive"


def check_state_freshness(state_path: str, max_age_sec: int):
    """The hung-loop detector. Returns (ok, reason)."""
    if not os.path.exists(state_path):
        return False, f"state file missing: {state_path}"
    age = time.time() - os.path.getmtime(state_path)
    if age > max_age_sec:
        return False, (f"state file is {int(age)}s old (>{max_age_sec}s): "
                       f"main loop HUNG")
    return True, "fresh"


def intervene(reason: str, log_path: str, state_path: str,
              dry_run: bool = False,
              cooldown_sec: int = DEFAULT_COOLDOWN_SEC) -> dict:
    """Alarm + respawn, cooldown-gated. Returns the intervention report."""
    res = {"reason": reason, "dry_run": dry_run, "respawned": False,
           "skipped_cooldown": False}
    now = time.time()
    # Cooldown: a recent intervention already covers this failure window
    try:
        with open(state_path, encoding="utf-8") as fh:
            last = json.load(fh).get("last_intervention_ts")
        if last and (now - float(last)) < cooldown_sec:
            res["skipped_cooldown"] = True
            return res
    except (OSError, ValueError) as err:
        # announced (silent-except budget): a missing/corrupt stamp means
        # "no intervention recorded" — proceed, but tell the operator
        sys.stderr.write(f"[deadman] cooldown stamp unreadable ({err}); "
                         f"treating as no prior intervention\n")
    # A dry run is a side-effect-free preview: it must NOT write the alarm
    # trail nor consume the cooldown (an operator test would otherwise
    # blind the watchdog for a full cooldown window).
    if dry_run:
        return res
    # Alarm line (the operator's audit trail of every watchdog action)
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} DEADMAN ALARM: {reason}\n")
    except OSError as err:
        res["log_error"] = str(err)
    # Cooldown stamp
    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump({"last_intervention_ts": now, "last_reason": reason},
                      fh, ensure_ascii=False)
    except OSError as err:
        res["state_error"] = str(err)
    # Respawn: kickstart -k = the documented deploy procedure (TERM ->
    # graceful stop_all -> launchd respawn -> D-12 adoption of survivors)
    if not dry_run:
        proc = subprocess.run(
            ["launchctl", "kickstart", "-k",
             f"gui/{os.getuid()}/{SUPERVISOR_LABEL}"],
            capture_output=True, text=True, timeout=60)
        res["respawned"] = proc.returncode == 0
        if proc.returncode != 0:
            res["respawn_error"] = (proc.stderr or proc.stdout).strip()[:200]
    return res


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="D-11 independent supervisor deadman (launchd job)")
    parser.add_argument("--live", action="store_true",
                        help="Run the real check against the live supervisor")
    parser.add_argument("--dry-run", action="store_true",
                        help="Alarm without the launchctl respawn")
    parser.add_argument("--sock", default=SOCK_PATH)
    parser.add_argument("--state-file", default=STATE_PATH)
    parser.add_argument("--log", default=LOG_PATH)
    parser.add_argument("--cooldown-sec", type=int,
                        default=DEFAULT_COOLDOWN_SEC)
    parser.add_argument("--socket-timeout", type=float, default=5.0)
    parser.add_argument("--state-max-age", type=int,
                        default=DEFAULT_STATE_MAX_AGE_SEC)
    args = parser.parse_args(argv)

    live_ok, live_reason = check_liveness(args.sock, args.socket_timeout)
    fresh_ok, fresh_reason = check_state_freshness(args.state_file,
                                                   args.state_max_age)
    if live_ok and fresh_ok:
        print("DEADMAN: supervisor HEALTHY (socket alive, state fresh)")
        return 0

    reason = "; ".join(r for ok, r in
                       ((live_ok, live_reason), (fresh_ok, fresh_reason))
                       if not ok)
    res = intervene(reason=reason, log_path=args.log,
                    state_path=DEADMAN_STATE, dry_run=args.dry_run,
                    cooldown_sec=args.cooldown_sec)
    if res.get("skipped_cooldown"):
        print(f"DEADMAN: FAIL ({reason}) — intervention skipped "
              f"(cooldown active)")
        return 1
    if args.dry_run:
        print(f"DEADMAN: FAIL ({reason}) — dry-run, respawn skipped")
        return 1
    if res.get("respawned"):
        print(f"DEADMAN: FAIL ({reason}) — RESPAWN triggered via launchctl")
        return 1
    print(f"DEADMAN: FAIL ({reason}) — RESPAWN FAILED: "
          f"{res.get('respawn_error', 'unknown')}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
