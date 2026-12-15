"""
maps_freshness_probe.py — CONTEXT.md map freshness probe (R5).

W-PATH-AUDIT-1211 R5 (11.12): knowledge maps (CONTEXT.md) carry an
`updated:` frontmatter date, but nothing measured whether the directory
they describe drifted past it. The vfs_sentinel projects maps, and R8
(automation of the `updated:` frontmatter) needs a measurement instrument
first — this probe is that instrument.

Signal (pure, stateless, read-only):
  * a map is a stale CANDIDATE when the mapped directory holds files
    newer than the map's `updated:` date (+1 day grace);
  * tier 1 (warning): candidate older than 7 days;
  * tier 2 (warning, ranked first): candidate older than 30 days, or a
    map with no parseable `updated:` frontmatter at all.

Advisory by contract (path_liveness_probe precedent): findings are
WARNINGS and never flip the ring — the 11.12 baseline data shows 62/72
maps stale by this signal, so a blocking tier would drown the grid. The
baseline itself is the R8 work queue. Escalation to blocking requires an
explicit the operator GO.

Excluded trees: same volatile/dead set as the other health-grid probes
plus the `Trash` archive zone. The map file itself never counts as
directory drift.
"""

import datetime
import os
import re

if __package__ in (None, ""):
    # direct execution: make the vault root importable before the package
    # import below (mirrors the sys_cli bin/ entrypoints).
    import sys as _sys
    _sys.path.insert(0, os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))

from and_os.lib.health_grid import BaseProbeResult

EXCLUDED_DIRS = {".venv", "venv", "node_modules", ".trash", "Trash",
                 ".git", ".archive", ".space", ".obsidian",
                 "__pycache__", "vault_shadow", "dev_snapshots"}
UPDATED_RE = re.compile(r"^updated:\s*[\"']?(\d{4}-\d{2}-\d{2})", re.M)
GRACE_DAYS = 1
TIER1_DAYS = 7
TIER2_DAYS = 30
MAX_LISTED = 8  # warnings cap; the full ranked list lives in details


def _find_maps(vault_root):
    maps = []
    for root, dirs, files in os.walk(vault_root):
        dirs[:] = [d for d in dirs if d not in EXCLUDED_DIRS]
        if "CONTEXT.md" in files:
            maps.append(os.path.join(root, "CONTEXT.md"))
    return sorted(maps)


def _updated_date(map_path):
    """The frontmatter `updated:` date as datetime, or None."""
    try:
        with open(map_path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(1024)
    except OSError:
        return None
    match = UPDATED_RE.search(head)
    if not match:
        return None
    try:
        return datetime.datetime.strptime(match.group(1), "%Y-%m-%d")
    except ValueError:
        return None


def _dir_newest_file(map_dir, map_path):
    """Newest mtime among the directory's files (map itself excluded)."""
    newest = 0.0
    try:
        names = os.listdir(map_dir)
    except OSError:
        return None
    for name in names:
        if name == "CONTEXT.md" or name.startswith("."):
            continue
        candidate = os.path.join(map_dir, name)
        try:
            newest = max(newest, os.path.getmtime(candidate))
        except OSError:
            continue
    if newest <= 0.0:
        return None
    return datetime.datetime.fromtimestamp(newest)


def scan(vault_root, now=None):
    """Pure scan: returns (candidates, totals). Candidates are ranked
    dicts {map, updated, age_days, newest_dir, tier} newest-first."""
    now = now or datetime.datetime.now()
    candidates = []
    totals = {"maps": 0, "no_frontmatter": 0}
    for map_path in _find_maps(vault_root):
        totals["maps"] += 1
        rel = os.path.relpath(map_path, vault_root)
        updated = _updated_date(map_path)
        newest = _dir_newest_file(os.path.dirname(map_path), map_path)
        if updated is None:
            totals["no_frontmatter"] += 1
            if newest is not None:
                candidates.append({
                    "map": rel, "updated": None,
                    "age_days": None,
                    "newest_dir": newest.date().isoformat(), "tier": 2,
                })
            continue
        # date semantics: `updated:` is a DATE (midnight); comparing a
        # datetime mtime against it with a 24h grace flags next-day drift
        # that is not real staleness. Day-count comparison is the honest
        # unit (sweep parity: maps_freshness_sweep uses the same math).
        if newest is None:
            continue
        drift_days = (newest.date() - updated.date()).days
        if drift_days <= GRACE_DAYS:
            continue
        age_days = (now - updated).days
        if age_days > TIER2_DAYS:
            tier = 2
        elif age_days > TIER1_DAYS:
            tier = 1
        else:
            continue
        candidates.append({
            "map": rel, "updated": updated.date().isoformat(),
            "age_days": age_days,
            "newest_dir": newest.date().isoformat(), "tier": tier,
        })
    candidates.sort(key=lambda c: (-c["tier"], -(c["age_days"] or 99999)))
    return candidates, totals


class MapsFreshnessProbe:
    """Ring 2.14 wrapper around scan() — advisory tier by contract."""

    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True,
            ) -> BaseProbeResult:
        result = BaseProbeResult(
            name="Ring 2.14: CONTEXT.md Map Freshness (R5)",
            ring=2)
        try:
            candidates, totals = scan(vault_root)
        except OSError as err:
            result.warnings.append(f"map freshness unmeasured ({err})")
            result.details["skipped"] = str(err)
            return result
        result.details.update(totals)
        result.details["stale_candidates"] = len(candidates)
        # advisory semantics (R3-F6-1 precedent): warnings never count
        for cand in candidates[:MAX_LISTED]:
            upd = cand["updated"] or "no-frontmatter"
            result.warnings.append(
                f"map stale: {cand['map']} (updated {upd}, "
                f"dir content through {cand['newest_dir']})")
        if len(candidates) > MAX_LISTED:
            result.warnings.append(
                f"... and {len(candidates) - MAX_LISTED} more "
                "(full ranked list: probe details)")
        result.details["stale_ranked"] = candidates[:25]
        return result
