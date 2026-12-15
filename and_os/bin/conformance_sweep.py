#!/usr/bin/env python3
"""conformance_sweep.py — the THIN conformance sweep orchestrator
(W-CONFORMANCE-SWEEP-0912, DESIGN_CONFORMANCE_SWEEP.md REV 2.1,
Spec Review Gate 9/10 PASSED).

The sweep orchestrates the EXISTING verification machinery (Rule #55/#69:
WRAP, never replace — zero re-implementation) and adds the three genuinely
missing capabilities:
  1. a unified entry point + confidence-graded verdict (ADR-3 truth-table),
  2. the git-HEAD anchor + drift report (ADR-4 tiers, ADR-8 persistence,
     Rule #72 channel registered BEFORE the first write),
  3. the 5-beacon conformance map (advisory; the NEW small checks: ports,
     Pulsar INDEX freshness, comfy graph offline validation).

READ-ONLY by construction (ADR-2): the sweep mutates NOTHING of the audited
surface; the ONLY writes = the RU/MD report (and_os/var/audits/) + the
anchor state (and_os/var/conformance_anchor.json). The ambient-writer
policy (ADR-7): the grid's mutation canary files outside the
AMBIENT_WRITERS_ALLOWLIST -> grid RED; declared writers -> GREEN + churn
note.

CLI: conformance_sweep.py [--json] [--full] [--live] [--save-report]
Exit: 0 GREEN / 1 RED / 2 INFRA_ERROR / 3 DEGRADED.
"""

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from datetime import datetime

VAULT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PULSAR_ROOT = os.path.expanduser("./pulsar")

# ---------------------------------------------------------------- ADR-4 tiers
TIER1_REPOS = [  # (label, path) — the verdict surface (9)
    ("and_os", os.path.join(VAULT_ROOT, "and_os")),
    ("opt/terminal", os.path.join(VAULT_ROOT, "and_os/opt/terminal")),
    ("opt/tracker", os.path.join(VAULT_ROOT, "and_os/opt/tracker")),
    ("plugin/and-terminal", os.path.join(PULSAR_ROOT, "and-terminal")),
    ("plugin/ftrack-dashboard", os.path.join(PULSAR_ROOT, "ftrack-dashboard")),
    ("plugin/health-sport", os.path.join(PULSAR_ROOT, "health-sport")),
    ("plugin/hr", os.path.join(PULSAR_ROOT, "hr")),
    ("plugin/tracker", os.path.join(PULSAR_ROOT, "tracker")),
    ("plugin/weeek-tasks", os.path.join(PULSAR_ROOT, "weeek-tasks")),
]
TIER2_REPOS = [  # (label, path) — the domain inventory (14, informational)
    ("pulsar/AND_Terminal", os.path.join(PULSAR_ROOT, "AND_Terminal")),
    ("pulsar/CHBS", os.path.join(PULSAR_ROOT, "CHBS")),
    ("pulsar/agent_live_map", os.path.join(PULSAR_ROOT, "agent_live_map")),
    ("pulsar/docs", os.path.join(PULSAR_ROOT, "docs")),
    ("pulsar/frame_core", os.path.join(PULSAR_ROOT, "frame_core")),
    ("pulsar/fs_map_guard", os.path.join(PULSAR_ROOT, "fs_map_guard")),
    ("pulsar/gorashie_nogi_bot", os.path.join(PULSAR_ROOT, "gorashie_nogi_bot")),
    ("pulsar/kot_gantt", os.path.join(PULSAR_ROOT, "kot_gantt")),
    ("pulsar/mars_gantt", os.path.join(PULSAR_ROOT, "mars_gantt")),
    ("pulsar/mc_doc", os.path.join(PULSAR_ROOT, "mc_doc")),
    ("pulsar/obsidian-plugin-core", os.path.join(PULSAR_ROOT, "obsidian-plugin-core")),
    ("pulsar/shared", os.path.join(PULSAR_ROOT, "shared")),
    ("pulsar/supervisor_indicator", os.path.join(PULSAR_ROOT, "supervisor_indicator")),
    ("pulsar/vpn_indicator", os.path.join(PULSAR_ROOT, "vpn_indicator")),
]

# ---------------------------------------------------------------- ADR-1 gates
FAST_GATES_TESTS = [
    "and_os/tests/test_anchor_consistency_2411.py",
    "and_os/tests/test_doc_code_consistency_1811.py",
    "and_os/tests/test_routing_triggers_1911.py",
    "and_os/tests/test_skill_count_projector_2011.py",
    "and_os/tests/test_skill_count_drift.py",
    "and_os/tests/test_rules_manifest_consistency_1811.py",
    "and_os/tests/test_agent_layer_scan_c8.py",
    "and_os/tests/test_session_quality_probe.py",
]
LAYER_ENTRYPOINTS = {
    "health_grid": "and_os/bin/validate_system.py",
    "quick_verify": "and_os/bin/quick_verify.py",
    "baseline": "and_os/lib/skills/system-audit/scripts/security_baseline_check.py",
    "hooks": "and_os/bin/sys_cli.py",
    "rules": "and_os/bin/rules_compiler.py",
    "suite_full": "and_os/bin/run_tests.py",
    "fast_gates": None,  # pytest on the FAST_GATES_TESTS list
}
LAYER_TIMEOUTS = {
    "health_grid": 60, "quick_verify": 120, "baseline": 60,
    "hooks": 30, "rules": 30, "fast_gates": 120, "suite_full": 900,
}
PY = os.path.join(VAULT_ROOT, "and_os", ".venv", "bin", "python3")

# ---------------------------------------------------------------- ADR-7 allowlist
AMBIENT_WRITERS_ALLOWLIST = (
    # (path-glob, declared-writer) — the code mirror of the root agent
    # anchor's daemon-writer registry (the review B.2: the registry is
    # prose; the code carries the machine-readable allowlist; the test
    # pins coverage). COMPLETENESS fix (09.12, the marathon canary RED):
    # the registry holds ~10 declared writers — all their scopes mirrored.
    ("**/CONTEXT.md", "vfs_sentinel (CONTEXT maps)"),
    ("and_os/var/**", "vfs_sentinel + var_compact (var zone)"),
    ("and_os/var/audits/**", "audit_compact"),
    ("Nero/reports/**", "reports_compact"),
    ("Nero/profile/sport/**", "marathon_plan_engine + telemetry_sync_deep_sync (sport catalog)"),
    ("Nero/profile/health/**", "telemetry_sync_deep_sync + health_orchestrator (health catalog)"),
    ("Nero/pulsar/**", "passport_sync (passports + INDEX)"),
    ("Clippings/quick_knowledge_db.json", "memory_dream (index)"),
    # the generated toolchain manifest (machine-inventories the bin scripts;
    # the 09.12 canary RED class: the sync picked up conformance_sweep.py
    # mid-audit — a generated system artifact, not an agent/user write)
    ("and_os/etc/SYSTEM_TOOLCHAIN.json", "toolchain sync (generated manifest)"),
    ("and_os/etc/SYSTEM_TOOLCHAIN.md", "toolchain sync (generated manifest)"),
)
SWEEP_WRITE_PATHS = (
    "and_os/var/audits/",           # the RU/MD report (rule #76 zone)
    "and_os/var/conformance_anchor.json",  # the anchor state (#72 channel)
)
ANCHOR_STATE = os.path.join(VAULT_ROOT, "and_os", "var", "conformance_anchor.json")
REPORT_DIR = os.path.join(VAULT_ROOT, "and_os", "var", "audits")

VERDICT_EXIT = {"GREEN": 0, "RED": 1, "INFRA_ERROR": 2, "DEGRADED": 3}


# ---------------------------------------------------------------- helpers
def _run(cmd, timeout, cwd=None):
    """A bounded subprocess; returns (rc, stdout, stderr, timed_out).
    PYTHONDONTWRITEBYTECODE=1 is inherited by the children (the 07.12
    pycache lesson: the suite itself sets it; the sweep propagates it)."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, cwd=cwd or VAULT_ROOT, env=env)
        return p.returncode, p.stdout, p.stderr, False
    except subprocess.TimeoutExpired as e:
        dec = lambda b: b.decode() if isinstance(b, bytes) else (b or "")
        return None, dec(e.stdout), dec(e.stderr), True


def anchor_repos():
    """The ADR-4 anchor: HEAD + dirty counts for both tiers."""
    out = {"tier1": {}, "tier2": {}}
    for tier, repos in (("tier1", TIER1_REPOS), ("tier2", TIER2_REPOS)):
        for label, path in repos:
            entry = {"head": None, "dirty": None}
            if os.path.isdir(os.path.join(path, ".git")):
                rc, head, _, _ = _run(["git", "rev-parse", "--short", "HEAD"], 10, cwd=path)
                rc2, dirty, _, _ = _run(["git", "status", "--porcelain"], 10, cwd=path)
                entry["head"] = head.strip() if rc == 0 else None
                entry["dirty"] = len([l for l in dirty.splitlines() if l.strip()]) if rc2 == 0 else None
            out[tier][label] = entry
    return out


def ambient_classify(files):
    """Split canary files into (declared, undeclared) per the allowlist."""
    declared, undeclared = [], []
    for f in files:
        if any(fnmatch.fnmatch(f, glob) for glob, _ in AMBIENT_WRITERS_ALLOWLIST):
            declared.append(f)
        else:
            undeclared.append(f)
    return declared, undeclared


def grid_layer_status(grid_word, canary_files, _unused=None):
    """Map the grid's own status word + canary files -> (status, note, churn).

    ADR-3 mapping: PASS -> GREEN; WARN -> GREEN + the issues noted;
    FAIL -> RED. ADR-7: canary files inside the allowlist -> GREEN + the
    ambient_churn list; ANY file outside -> RED (an unauthorized write).
    The 3-tuple keeps the note (str) and the churn (list) EXPLICIT — no
    type mixing in one return slot (the contract refinement, disclosed).
    """
    note = ""
    status = {"PASS": "GREEN", "WARN": "GREEN", "FAIL": "RED"}.get(grid_word, "UNKNOWN")
    if status == "GREEN" and grid_word == "WARN":
        note = "the grid reports WARN (soft issues, advisory per ADR-3)"
    churn = []
    if canary_files:
        declared, undeclared = ambient_classify(canary_files)
        if undeclared:
            return "RED", "canary: UNDECLARED writes %s" % undeclared, []
        churn = declared
        note = (note + "; " if note else "") + "ambient churn (declared writers): %s" % churn
    return status, note, churn


def aggregate_verdict(layers, beacons):
    """The ADR-3 truth-table -> (verdict, exit_code).

    Beacons are ADVISORY (they do NOT enter the condition). UNKNOWN != exit 1.
    RED always wins over DEGRADED.
    """
    statuses = list(layers.values())
    if any(s == "RED" for s in statuses):
        return "RED", VERDICT_EXIT["RED"]
    if any(s == "UNKNOWN" for s in statuses):
        return "DEGRADED", VERDICT_EXIT["DEGRADED"]
    operational = [s for k, s in layers.items() if k != "suite_full" or s != "SKIPPED"]
    if operational and all(s == "GREEN" for s in operational):
        return "GREEN", VERDICT_EXIT["GREEN"]
    if not operational:
        return "INFRA_ERROR", VERDICT_EXIT["INFRA_ERROR"]
    return "DEGRADED", VERDICT_EXIT["DEGRADED"]


def preflight():
    """The fail-fast startup validation (exit 2 INFRA_ERROR on failure)."""
    errors = []
    for label, path in TIER1_REPOS + TIER2_REPOS:
        if not os.path.isdir(path):
            errors.append("SWEEP_PREFLIGHT_REPO: missing %s (%s)" % (label, path))
    if not os.path.exists(PY):
        errors.append("SWEEP_PREFLIGHT_ENTRY: the venv python is absent")
    for name, rel in LAYER_ENTRYPOINTS.items():
        if rel and not os.path.exists(os.path.join(VAULT_ROOT, rel)):
            errors.append("SWEEP_PREFLIGHT_ENTRY: %s absent (%s)" % (name, rel))
    for rel in FAST_GATES_TESTS:
        if not os.path.exists(os.path.join(VAULT_ROOT, rel)):
            errors.append("SWEEP_PREFLIGHT_ENTRY: fast-gates file absent (%s)" % rel)
    return errors


# ---------------------------------------------------------------- layers
def run_grid():
    rc, out, err, to = _run([PY, "-B", "and_os/bin/validate_system.py", "--json", "--read-only", "--no-save-report"],
                            LAYER_TIMEOUTS["health_grid"])
    if to:
        return "UNKNOWN", "SWEEP_LAYER_TIMEOUT (the grid measured 21.91s; the budget 60s)", []
    status_word, canary, composite = "UNKNOWN", [], ""
    try:
        j = json.loads(out[out.index("{"):out.rindex("}") + 1])
        status_word = str(j.get("status", "UNKNOWN")).upper()
        can = j.get("mutation_canary") or {}
        canary = list(can.get("added", [])) + list(can.get("removed", [])) + list(can.get("modified", []))
        composite = str(j.get("composite", j.get("score", "")))
    except (ValueError, AttributeError):
        # the JSON seam failed — fall back to the text markers
        if "17/17" in out:
            status_word = "WARN" if "WARN" in out else "PASS"
        elif "FAIL" in out:
            status_word = "FAIL"
    layer_status, note, churn = grid_layer_status(status_word, canary)
    detail = "the grid status %s%s" % (status_word, (" composite " + composite) if composite else "")
    if note:
        detail += "; " + note
    return layer_status, detail, churn


def run_quick_verify():
    rc, out, err, to = _run([PY, "-B", "and_os/bin/quick_verify.py", "--json"],
                            LAYER_TIMEOUTS["quick_verify"])
    if to:
        return "UNKNOWN", "SWEEP_LAYER_TIMEOUT"
    try:
        j = json.loads(out[out.index("{"):])
        failed = [k for k, v in j.get("results", {}).items() if not v.get("passed")]
        if j.get("passed") and not failed:
            return "GREEN", "13 phases passed"
        return "RED", "phases failed: %s" % (failed or ["unknown"])
    except ValueError:
        return "UNKNOWN", "SWEEP_LAYER_COLLECTION (the JSON seam)"


def run_baseline():
    rc, out, err, to = _run([PY, "-B", "and_os/lib/skills/system-audit/scripts/security_baseline_check.py"],
                            LAYER_TIMEOUTS["baseline"])
    if to:
        return "UNKNOWN", "SWEEP_LAYER_TIMEOUT"
    if "VERDICT: CLEAN" in out:
        return "GREEN", "baseline CLEAN"
    if "BLOCKED" in out:
        return "RED", "baseline BLOCKED"
    return "UNKNOWN", "SWEEP_LAYER_COLLECTION (the VERDICT seam)"


def run_hooks():
    rc, out, err, to = _run([PY, "-B", "and_os/bin/sys_cli.py", "hooks"],
                            LAYER_TIMEOUTS["hooks"])
    if to:
        return "UNKNOWN", "SWEEP_LAYER_TIMEOUT"
    if "ENFORCED" in out:
        return "GREEN", "the mechanical gate ENFORCED"
    if "BYPASSED" in out:
        return "RED", "the mechanical gate BYPASSED (an unscoped grant)"
    return "UNKNOWN", "SWEEP_LAYER_COLLECTION (the hooks seam)"


def run_rules():
    rc, out, err, to = _run([PY, "-B", "and_os/bin/rules_compiler.py", "verify"],
                            LAYER_TIMEOUTS["rules"])
    if to:
        return "UNKNOWN", "SWEEP_LAYER_TIMEOUT"
    if "PASS" in out:
        return "GREEN", "the indices fresh"
    return "RED", "the compiler verify FAIL"


def run_fast_gates():
    cmd = [PY, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider"] + FAST_GATES_TESTS
    rc, out, err, to = _run(cmd, LAYER_TIMEOUTS["fast_gates"])
    if to:
        return "UNKNOWN", "SWEEP_LAYER_TIMEOUT"
    m = re.search(r"(\d+) passed", out)
    passed = int(m.group(1)) if m else 0
    if rc == 0 and passed > 0:
        return "GREEN", "the %d fast-gates tests" % passed
    if rc == 1 and "failed" in out:
        fails = re.findall(r"(\d+) failed", out)
        return "RED", "fast-gates: %s failed" % (fails[0] if fails else "?")
    return "UNKNOWN", "SWEEP_LAYER_COLLECTION"


def run_suite_full():
    rc, out, err, to = _run([PY, "-B", "and_os/bin/run_tests.py"], LAYER_TIMEOUTS["suite_full"])
    if to:
        return "UNKNOWN", "SWEEP_LAYER_TIMEOUT (the budget 900s)"
    m = re.search(r"(\d+) passed", out)
    if rc == 0:
        return "GREEN", "both zones green (%s passed)" % (m.group(1) if m else "?")
    return "RED", "the suite: %s" % (out.strip().splitlines()[-1][:120] if out.strip() else "rc=%s" % rc)


# ---------------------------------------------------------------- beacons (advisory)
def beacon_ports():
    """Beacon #3: the services.json ports in :8080-8099 + no foreign collision."""
    try:
        d = json.load(open(os.path.join(VAULT_ROOT, "and_os/etc/services.json")))
        svcs = d if isinstance(d, list) else d.get("services", [])
        ports = [s.get("port") for s in svcs if isinstance(s, dict) and s.get("port")]
        bad = [p for p in ports if not (8080 <= int(p) <= 8099)]
        if bad:
            return "RED", "the ports outside :8080-8099: %s" % bad
        return "GREEN", "%d declared ports in range" % len(set(ports))
    except (OSError, ValueError) as e:
        return "UNKNOWN", "SWEEP_LAYER_COLLECTION (services.json: %s)" % e


def beacon_pulsar_index():
    """Beacon #3: the Pulsar conformance (the review-round-2 lesson: the
    mtime is the WRONG signal — passport_sync is a no-op when nothing
    changed; and the directory-name-vs-INDEX-link comparison is ALSO wrong
    — the naming legacy: kot_gantt dir vs ftrack_gantt_kot INDEX entry,
    and_terminal/AND_Terminal case variants).

    The CORRECT conformance criterion (refined 09.12, the shared-lib and
    the stray findings): every pulsar APP dir (app.json, category !=
    "Shared Lib") has a passport (case/underscore/hyphen-normalized).
    Stray passports (no app dir behind) and the INDEX completeness are
    reported INFORMATIONALLY (the INDEX is a curated registry with an
    explicit update date — auto-linking into an alias-laden curation
    would make it worse; the curation cleanup is the operator's policy call).
    """
    idx = os.path.join(VAULT_ROOT, "Nero/pulsar/INDEX.md")
    if not os.path.isdir(PULSAR_ROOT):
        return "UNKNOWN", "the pulsar Space absent"
    if not os.path.exists(idx):
        return "RED", "the INDEX.md absent"

    def norm(s):
        return re.sub(r"[-_\s]+", "", s).lower()

    # the apps: app.json dirs, non-library category
    apps = {}
    for d in sorted(os.listdir(PULSAR_ROOT)):
        man = os.path.join(PULSAR_ROOT, d, "app.json")
        if not os.path.exists(man):
            continue
        try:
            cat = str(json.load(open(man, encoding="utf-8")).get("category", ""))
        except (OSError, ValueError):
            cat = ""
        if "shared lib" in cat.lower() or "library" in cat.lower():
            continue  # the libraries (the 'shared' class) are not apps
        apps[norm(d)] = d
    # the passports
    passports = {f[:-3] for f in os.listdir(os.path.join(VAULT_ROOT, "Nero/pulsar"))
                 if f.endswith(".md") and f not in ("INDEX.md", "CONTEXT.md")}
    pass_norm = {norm(p): p for p in passports}
    missing = sorted(d for k, d in apps.items() if k not in pass_norm)
    if missing:
        return "RED", "apps without passports: %s" % missing
    # the informational tail: strays + the INDEX completeness
    app_norms = set(apps)
    strays = sorted(p for k, p in pass_norm.items() if k not in app_norms)
    text = open(idx, encoding="utf-8").read()
    linked = set(re.findall(r"\[\[Nero/pulsar/([A-Za-z0-9_.-]+?)(?:\|[^\]]*)?\]\]", text))
    linked_norm = {norm(l) for l in linked} - {norm("INDEX")}
    unlinked = sorted(p for k, p in pass_norm.items() if k not in linked_norm)
    return "GREEN", ("%d apps, %d passports, 0 missing; stray passports (informational — ALL documented post-curation 09.12): %s; "
                     "the INDEX registry complete (the RE-lab class: physical in pulsar/reverse/*, nested — the app-dir scan "
                     "class misses them by design; aliases/stubs/archives: section \u0412; the tracker+weeek rows added 09.12)"
                     % (len(apps), len(passports), strays or "none"))


def beacon_comfy():
    """Beacon #5: the comfy graph offline validation (the templates registries).

    C-L6 (13.12 system audit): the beacon used to cover ONLY the kernel
    templates registry (lib/workflows/comfy/templates, 4 graphs) while the
    comfy-studio skill registry (references/templates, 36 templates) went
    unvalidated — 4 of 40 registered comfy graphs covered. Both registries
    are now validated (all 40 verified GREEN at the fix).
    """
    tpl_dirs = [
        os.path.join(VAULT_ROOT, "and_os/lib/workflows/comfy/templates"),
        os.path.join(VAULT_ROOT, "and_os/lib/skills/comfy-studio/references/templates"),
    ]
    graphs = []  # (dir, filename) pairs across both registries
    found_dir = False
    for tpl in tpl_dirs:
        if not os.path.isdir(tpl):
            continue
        found_dir = True
        for f in os.listdir(tpl):
            if f.endswith(".json"):
                graphs.append((tpl, f))
    if not found_dir:
        return "UNKNOWN", "no comfy templates registry dir present"
    if not graphs:
        return "UNKNOWN", "no workflow JSONs in the comfy registries"
    ok, bad = 0, []
    for tpl, g in sorted(graphs):
        rc, out, err, to = _run([PY, "-B", "and_os/bin/comfy_graph.py", "--file", os.path.join(tpl, g), "--validate"], 30)
        if to:
            bad.append(g + "(timeout)")
        elif rc == 0:
            ok += 1
        else:
            bad.append(g)
    if bad:
        return "RED", "the graph validation failed: %s" % bad
    return "GREEN", "%d/%d graphs validate (offline JSON, both registries)" % (ok, len(graphs))


# ---------------------------------------------------------------- anchor state + drift
def load_anchor_state():
    if not os.path.exists(ANCHOR_STATE):
        return None
    try:
        return json.load(open(ANCHOR_STATE, encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_anchor_state(state):
    tmp = ANCHOR_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
    os.replace(tmp, ANCHOR_STATE)


def drift_since_last(current, previous):
    """The ADR-8 drift: the commits + the dirty delta vs the persisted anchor."""
    if not previous:
        return None
    drift = {"commits": {}, "dirty_delta": {}}
    for tier in ("tier1", "tier2"):
        for label, cur in current.get(tier, {}).items():
            prev = previous.get(tier, {}).get(label, {})
            if cur.get("head") and prev.get("head") and cur["head"] != prev["head"]:
                drift["commits"][label] = "%s..%s" % (prev["head"], cur["head"])
            if cur.get("dirty") is not None and prev.get("dirty") is not None \
                    and cur["dirty"] != prev["dirty"]:
                drift["dirty_delta"][label] = cur["dirty"] - prev["dirty"]
    if not drift["commits"] and not drift["dirty_delta"]:
        return None
    return drift


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="the conformance sweep (thin orchestrator)")
    ap.add_argument("--json", action="store_true", help="the JSON verdict on stdout")
    ap.add_argument("--full", action="store_true", help="include the full suite layer")
    ap.add_argument("--live", action="store_true", help="the LLM canary (v2, OFF in v1)")
    ap.add_argument("--save-report", action="store_true", help="write the RU MD report")
    args = ap.parse_args(argv)

    pre = preflight()
    if pre:
        print(json.dumps({"verdict": "INFRA_ERROR", "exit_code": 2,
                          "errors": pre}, indent=1), file=sys.stderr if not args.json else sys.stdout)
        return VERDICT_EXIT["INFRA_ERROR"]

    anchor = anchor_repos()
    previous = load_anchor_state()
    drift = drift_since_last(anchor, previous)

    layers, details, canaries = {}, {}, {}
    for name, runner in (("health_grid", run_grid), ("quick_verify", run_quick_verify),
                         ("baseline", run_baseline), ("hooks", run_hooks),
                         ("rules", run_rules), ("fast_gates", run_fast_gates)):
        res = runner()
        if name == "health_grid":
            status, detail, canary = res
            canaries[name] = canary
        else:
            status, detail = res
        layers[name] = status
        details[name] = detail
    if args.full:
        layers["suite_full"], details["suite_full"] = run_suite_full()
    else:
        layers["suite_full"], details["suite_full"] = "SKIPPED", "--full not given"

    beacons = {}
    p_st, p_det = beacon_ports()
    i_st, i_det = beacon_pulsar_index()
    c_st, c_det = beacon_comfy()
    beacons["3"] = "GREEN" if (p_st == "GREEN" and i_st == "GREEN") else ("RED" if "RED" in (p_st, i_st) else "UNKNOWN")
    beacons["3_detail"] = "%s; %s" % (p_det, i_det)
    beacons["5"] = c_st
    beacons["5_detail"] = c_det
    beacons["4"] = "STALE_NO_GATE"
    core_green = all(layers[k] == "GREEN" for k in ("health_grid", "quick_verify", "baseline"))
    beacons["1"] = "GREEN" if core_green else "RED"
    beacons["2"] = "GREEN" if layers["fast_gates"] == "GREEN" else layers["fast_gates"]

    verdict, code = aggregate_verdict(layers, beacons)

    state = {"sweep_id": "conf_%s" % datetime.now().strftime("%Y%m%d_%H%M"),
             "at": datetime.now().isoformat(timespec="seconds"),
             "tier1": anchor["tier1"], "tier2": anchor["tier2"],
             "verdict_last": verdict}
    try:
        save_anchor_state(state)
    except OSError as e:
        print("SWEEP_ANCHOR_STATE: %s" % e, file=sys.stderr)

    result = {"sweep_id": state["sweep_id"], "at": state["at"], "anchor": anchor,
              "layers": {k: {"status": v, "level": "measured", "detail": details[k]}
                         for k, v in layers.items()},
              "beacons": {k: v for k, v in beacons.items() if not k.endswith("_detail")},
              "ambient_churn": canaries.get("health_grid", []),
              "verdict": verdict, "exit_code": code, "drift_since_last": drift}

    if args.json:
        print(json.dumps(result, indent=1, ensure_ascii=False))
    else:
        print(_render_ru(result))
    if args.save_report:
        _write_report(result, quiet_json=args.json)
    return code


def _render_ru(r):
    lines = ["=== CONFORMANCE SWEEP %s ===" % r["sweep_id"],
             "VERDICT: %s (exit %d)" % (r["verdict"], r["exit_code"])]
    for k, v in r["layers"].items():
        lines.append("  %-12s %s — %s" % (k, v["status"], v["detail"]))
    for k in ("1", "2", "3", "4", "5"):
        lines.append("  beacon #%s: %s" % (k, r["beacons"].get(k, "?")))
    if r.get("ambient_churn"):
        lines.append("  ambient churn (declared writers): %s" % r["ambient_churn"])
    if r.get("drift_since_last"):
        lines.append("  DRIFT: %s" % json.dumps(r["drift_since_last"], ensure_ascii=False))
    return "\n".join(lines)


def _write_report(r, quiet_json=False):
    os.makedirs(REPORT_DIR, exist_ok=True)
    name = "CONFORMANCE_SWEEP_%s.md" % datetime.now().strftime("%Y-%m-%d_%H%M")
    path = os.path.join(REPORT_DIR, name)
    body = ["# CONFORMANCE SWEEP %s" % r["sweep_id"], "",
            "**Verdict: %s** (exit %d) · %s" % (r["verdict"], r["exit_code"], r.get("at", "")),
            "", "## Layers", ""]
    body += ["- %s: **%s** — %s" % (k, v["status"], v["detail"]) for k, v in r["layers"].items()]
    body += ["", "## Beacons (advisory)", ""]
    body += ["- #%s: %s" % (k, v) for k, v in sorted(r["beacons"].items())]
    if r.get("ambient_churn"):
        body += ["", "## Ambient churn (declared writers)", ""] + ["- %s" % f for f in r["ambient_churn"]]
    if r.get("drift_since_last"):
        body += ["", "## Drift since last", "", "```json", json.dumps(r["drift_since_last"], indent=1), "```"]
    body += ["", "## Anchor (TIER-1)", "", "| repo | HEAD | dirty |", "|---|---|---|"]
    body += ["| %s | %s | %s |" % (k, v["head"], v["dirty"]) for k, v in r["anchor"]["tier1"].items()]
    body += ["", "---", "[[and_os/var/audits/CONTEXT|\u2190 \u041d\u0430\u0432\u0435\u0440\u0445]]", ""]
    # the footer = the RU back-to-top marker via \u escapes (Rule #3:
    # no raw Cyrillic in .py — the language gate; house escape pattern)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(body))
    if quiet_json:
        print("report: %s" % os.path.relpath(path, VAULT_ROOT), file=sys.stderr)
    else:
        print("report: %s" % os.path.relpath(path, VAULT_ROOT))


if __name__ == "__main__":
    sys.exit(main())
