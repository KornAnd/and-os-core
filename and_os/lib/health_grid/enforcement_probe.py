"""
enforcement_probe.py — L2 enforcement-surface health probe (R-EN5).

W-PATH-AUDIT-1211 R-EN5 (11.12): with the L6 sqlite grants purged (R0),
the island enforcement for the home-cwd rests on a single point — the L2
fs_map_guard OpenCode plugin (native permission.evaluate hook, engine
and_os/bin/fs_guard.py). If the plugin fails to load (config error,
plugin upgrade, missing package), the island gate SILENTLY disappears
for every session: probes VERIFIED this is the only remaining layer.

This probe makes that surface statically checkable at every audit run:

  1. ~/.config/opencode/opencode.json parses and registers the
     fs_map_guard plugin (object form with options.engine, or bare path).
  2. The plugin package exists on disk with its declared entrypoint.
  3. The engine referenced by options.engine exists and parses (ast).
  4. Island roots are in place: every island of the canonical registry
     (and_os/etc/islands_registry.json) has at least one edit/ask
     permission rule covering it in any of the historical path forms.

Blocking tier by design: a missing enforcement surface IS the defect
(this probe exists precisely so its absence never passes silently).
Read-only: the probe reads config only, never writes.
"""

import ast
import json
import os

if __package__ in (None, ""):
    # direct execution: make the vault root importable before the package
    # import below (mirrors the sys_cli bin/ entrypoints).
    import sys as _sys
    _sys.path.insert(0, os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))

from and_os.lib.health_grid import BaseProbeResult

OPENCODE_CONFIG = os.path.expanduser("~/.config/opencode/opencode.json")
PLUGIN_NAME = "fs_map_guard"


def _plugin_entry(plugins):
    """The registered fs_map_guard entry (object or string form) or None."""
    for entry in plugins or []:
        if isinstance(entry, str) and entry.rstrip("/").endswith(PLUGIN_NAME):
            return {"package": entry, "engine": None}
        if isinstance(entry, dict):
            pkg = entry.get("package", "")
            if pkg.rstrip("/").endswith(PLUGIN_NAME):
                opts = entry.get("options") or {}
                return {"package": pkg, "engine": opts.get("engine")}
    return None


def _entrypoint_exists(pkg_dir):
    """The package.json exports '.' target exists (TS sources layout)."""
    pkg_json = os.path.join(pkg_dir, "package.json")
    if not os.path.isfile(pkg_json):
        return False, "package.json missing"
    try:
        with open(pkg_json, encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError) as err:
        return False, f"package.json unreadable ({err})"
    exports = manifest.get("exports") or {}
    target = exports.get(".") if isinstance(exports, dict) else None
    if target is None:
        target = manifest.get("main")
    if target is None:
        return False, "no exports '.' and no main in package.json"
    target = target.lstrip("./")
    if not os.path.isfile(os.path.join(pkg_dir, target)):
        return False, f"entrypoint {target} missing"
    return True, target


def _engine_ok(engine_path):
    """The engine file exists and parses as Python."""
    if not engine_path:
        return False, "no options.engine registered"
    if not os.path.isfile(engine_path):
        return False, f"engine file missing ({engine_path})"
    try:
        with open(engine_path, encoding="utf-8") as fh:
            ast.parse(fh.read())
    except (OSError, SyntaxError) as err:
        return False, f"engine does not parse ({err})"
    return True, engine_path


def _island_roots_ok(permissions, islands):
    """Every island covered by at least one edit/ask rule (any form)."""
    covered = []
    missing = []
    edit_ask = [p for p in permissions
                if p.get("action") == "edit" and p.get("effect") == "ask"]
    resources = [str(p.get("resource", "")) for p in edit_ask]
    for island in islands:
        if any(island in res for res in resources):
            covered.append(island)
        else:
            missing.append(island)
    return covered, missing


def check_enforcement_surface(vault_root):
    """Pure check function: returns (issues, warnings, details)."""
    issues = []
    warnings = []
    details = {}

    # 1. config + plugin registration
    if not os.path.isfile(OPENCODE_CONFIG):
        issues.append(f"opencode config missing: {OPENCODE_CONFIG}")
        details["config"] = "missing"
        return issues, warnings, details
    try:
        with open(OPENCODE_CONFIG, encoding="utf-8") as fh:
            config = json.load(fh)
    except (OSError, ValueError) as err:
        issues.append(f"opencode config unreadable ({err})")
        return issues, warnings, details
    details["config"] = OPENCODE_CONFIG

    entry = _plugin_entry(config.get("plugins"))
    if entry is None:
        issues.append(
            f"L2 plugin {PLUGIN_NAME!r} NOT registered in plugins[] — the "
            "island enforcement surface for home-cwd is GONE")
        return issues, warnings, details

    # 2. package + entrypoint
    pkg_dir = entry["package"]
    ok, info = _entrypoint_exists(pkg_dir)
    if ok:
        details["plugin_entrypoint"] = info
    else:
        issues.append(f"L2 plugin package broken: {info} ({pkg_dir})")

    # 3. engine (explicit registration; the default engine fallback in the
    #    plugin source is not probe-able statically — warn when absent).
    if entry["engine"]:
        ok, info = _engine_ok(entry["engine"])
        if ok:
            details["engine"] = info
        else:
            issues.append(f"L2 engine broken: {info}")
    else:
        warnings.append(
            "no explicit options.engine — plugin runs on its built-in "
            "default engine path (not statically verifiable)")

    # 4. island roots vs the canonical registry
    islands_rel = os.path.join(vault_root, "and_os", "etc",
                               "islands_registry.json")
    try:
        with open(islands_rel, encoding="utf-8") as fh:
            registry = json.load(fh)
        islands = [item["dir"] for item in registry.get("islands", [])]
    except (OSError, ValueError, KeyError, TypeError) as err:
        warnings.append(f"island registry unreadable ({err}) — "
                        "island-roots coverage unmeasured")
        islands = []
    if islands:
        permissions = config.get("permissions") or []
        if isinstance(permissions, dict):
            permissions = permissions.get("permission", [])
        covered, missing = _island_roots_ok(permissions, islands)
        details["islands_covered"] = len(covered)
        if missing:
            issues.append(
                f"island roots missing for: {', '.join(missing)} "
                "(no edit/ask rule in any path form)")
    return issues, warnings, details


class EnforcementProbe:
    """Ring 2.13 wrapper around check_enforcement_surface()."""

    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True,
            ) -> BaseProbeResult:
        result = BaseProbeResult(
            name="Ring 2.13: L2 Enforcement Surface "
                 "(fs_map_guard plugin + island roots)",
            ring=2)
        try:
            issues, warnings, details = check_enforcement_surface(vault_root)
        except OSError as err:  # pragma: no cover — defensive
            issues = [f"enforcement surface unmeasured ({err})"]
            warnings = []
            details = {}
        result.errors.extend(issues)
        result.warnings.extend(warnings)
        result.details.update(details)
        if issues:
            result.passed = False
            result.issues_count = len(issues)
        return result
