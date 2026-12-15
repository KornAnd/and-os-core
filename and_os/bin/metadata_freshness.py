#!/usr/bin/env python3
"""
metadata_freshness.py — governance-doc `updated:` frontmatter automation
(W-PATH-AUDIT-1211 R8, 11.12; audit S8: stale `updated:` metadata on the
root governance docs, no automation).

Stateless by design (Rule #72: no new data channel — no state file, no
var_retention entry): the signal is `mtime > updated:` (a file rewritten
after its declared update date). When stale, the `updated:` frontmatter
field is bumped to today; everything else in the file is preserved
byte-for-byte. Whitespace-only touches may bump the date one day early —
accepted semantic (the field means 'last written', not 'last semantically
edited').

ROUTING.md carries `reviewed:` (semantic review stamp, ttl: STATIC) —
the tool NEVER stamps it automatically (an honest date means a real
review happened); it only REPORTS `review_overdue` when the stamp is
older than REVIEW_TTL_DAYS, surfacing the review cycle (audit V7).

Wired into quick_verify as a self-healing phase (the phase-8 rules-index
precedent): the pre-commit filter is the daily chain, so a governance
edit is followed by a bump at the first significant task.
"""

import datetime
import os
import re
import sys

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks.

VAULT_ROOT = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", ".."))

# Governance docs with an `updated:` frontmatter field (bumpable).
BUMP_TARGETS = ("AGENTS.md", "SYSTEM.md")
# Docs with a semantic `reviewed:` stamp (report-only, never auto-stamped).
REVIEW_TARGETS = ("and_os/lib/skills/ROUTING.md",)
REVIEW_TTL_DAYS = 90
GRACE_DAYS = 1

# Quoted dates are the Clippings-map convention (`updated: "2026-10-30"`);
# the quote character is captured and preserved on the bump.
UPDATED_RE = re.compile(r"^(updated:\s*)([\"']?)(\d{4}-\d{2}-\d{2})(\s*$)",
                        re.MULTILINE)
REVIEWED_RE = re.compile(r"^(reviewed:\s*)(\d{4}-\d{2}-\d{2})(\s*$)",
                         re.MULTILINE)


def _frontmatter_dates(text):
    """Returns (updated_iso, reviewed_iso) or (None, None) parts."""
    if not text.startswith("---"):
        return (None, None)
    # split on the closing delimiter: head[0] = '---' + the frontmatter
    # block (the first '\n---' in the text closes it).
    parts = text.split("\n---", 2)
    block = parts[0][3:] if len(parts) > 1 else text[:400]
    up = UPDATED_RE.search(block)
    rev = REVIEWED_RE.search(block)
    return (up.group(3) if up else None,
            rev.group(2) if rev else None)


def _bump_field(text, pattern, today_iso):
    """Replaces the first frontmatter date field with today, preserving
    the capture layout (prefix, optional quote, date, suffix)."""
    def _sub(m):
        groups = m.groups()
        date_idx = next(i for i, g in enumerate(groups, start=1)
                        if g and g[0].isdigit())
        parts = list(groups)
        parts[date_idx - 1] = today_iso
        return "".join(p if p else "" for p in parts)
    return pattern.sub(_sub, text, count=1)


def scan(vault_root=None, now=None):
    """Pure scan: returns the report dict (no writes)."""
    vault_root = vault_root or VAULT_ROOT
    now = now or datetime.date.today()
    today_iso = now.isoformat()
    report = {"today": today_iso, "bumped": [], "fresh": [],
              "review_overdue": [], "missing_field": [], "unreadable": []}
    for rel in BUMP_TARGETS:
        path = os.path.join(vault_root, rel)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            report["unreadable"].append(rel)
            continue
        updated_iso, _ = _frontmatter_dates(text)
        if updated_iso is None:
            report["missing_field"].append(rel)
            continue
        try:
            mtime = datetime.date.fromtimestamp(os.path.getmtime(path))
        except OSError:
            report["unreadable"].append(rel)
            continue
        if (mtime - datetime.date.fromisoformat(updated_iso)).days \
                > GRACE_DAYS:
            report["bumped"].append({"file": rel, "was": updated_iso,
                                     "now": today_iso})
        else:
            report["fresh"].append(rel)
    for rel in REVIEW_TARGETS:
        path = os.path.join(vault_root, rel)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            report["unreadable"].append(rel)
            continue
        _, reviewed_iso = _frontmatter_dates(text)
        if reviewed_iso is None:
            report["missing_field"].append(rel)
            continue
        age = (now - datetime.date.fromisoformat(reviewed_iso)).days
        if age > REVIEW_TTL_DAYS:
            report["review_overdue"].append(
                {"file": rel, "reviewed": reviewed_iso, "age_days": age})
    return report


def apply_bumps(vault_root=None, now=None):
    """Scan + write the bumps. Returns the same report shape."""
    vault_root = vault_root or VAULT_ROOT
    report = scan(vault_root, now)
    for entry in report["bumped"]:
        path = os.path.join(vault_root, entry["file"])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            new_text = _bump_field(text, UPDATED_RE, entry["now"])
            if new_text != text:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(new_text)
        except OSError as err:
            report["unreadable"].append(f"{entry['file']} (write: {err})")
    return report


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--apply", action="store_true",
                        help="write the bumps (default: dry-run report)")
    parser.add_argument("--vault", default=VAULT_ROOT)
    args = parser.parse_args()
    report = apply_bumps(args.vault) if args.apply else scan(args.vault)
    print(report and __import__("json").dumps(report, ensure_ascii=False,
                                              indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
