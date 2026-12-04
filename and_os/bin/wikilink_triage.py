#!/usr/bin/env python3
"""wikilink_triage.py — wikilink triage (permanent module, 02.12).

Promoted from the f7 core-finish wave scratch script (26.11, audit
A1-7) by the 02.12 full-audit remediation (F-H): the scratch home
(and_os/var/scratch/) is a grow+purge machine zone — a test-imported
module there was uncollectable after the next var_compact and aborted
the whole suite run. The permanent home is and_os/bin/ (Fast-Track
tool, the same class as link_graph_orphans.py).

Classifies EVERY unresolved wikilink of the note graph (the WARNING
metric `unresolved_wikilinks`, the same resolution semantics as
health_grid.graph_probe) into actionable classes:

  - placeholder         : empty / TBD-ish target (no candidate possible);
  - attachment-resolved : target exists on disk as a NON-md file
                          (png/pdf/base/...; the 22.11 reconciliation
                          showed the bulk of this metric is exactly this);
  - unambiguous-fix     : the target carries a path prefix and exactly
                          ONE visible .md file matches its basename —
                          the link is fixable by path/case correction;
                          auto-applied ONLY to live and_os/ sources
                          (Fast-Track) with the active cg_workspace
                          session zone excluded; island sources are
                          reported, never rewritten by this script;
  - archive             : an .md candidate exists under the sovereign
                          archive (~/.and_os/archive) — moved, not lost;
  - dead                : no candidate anywhere — the report for the operator.

02.12 (c1, core finish 2, 26.11 — carried over): the disk index is
STEM-KEYED for .md files (a bare target "Atlas" matches the live
Atlas.md note; the old full-filename keying made md candidates never
match, so "dead" contained false positives). Non-md files keep the
full-filename key (attachment targets carry the extension).

02.12 (c1): the report lists targets as PLAIN TEXT (no [[...]]
brackets) — the report note itself must not create new broken links.

Read-only by default; --apply enables the safe auto-fix class.
Reports: and_os/var/audits/ (the registered system-report zone,
Rule #76/72; overwrite-mode single files, the audit_compact cap
applies).

CLI:
  wikilink_triage.py           — classify, write the reports
  wikilink_triage.py --apply   — additionally apply the
                                 unambiguous-fix class
"""
import json
import os
import re
import sys
import unicodedata

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
sys.path.insert(0, VAULT_ROOT)

from and_os.lib.health_grid.graph_probe import _scan_visible_graph, IGNORE_DIRS  # noqa: E402

ARCHIVE_ROOT = os.path.expanduser("~/.and_os/archive")
REPORTS_DIR = os.path.join(VAULT_ROOT, "and_os", "var", "audits")
REPORT_MD = os.path.join(REPORTS_DIR, "wikilink_triage_report.md")
REPORT_JSON = os.path.join(REPORTS_DIR, "wikilink_triage.json")
# Active-session zone (T8, 26.11): never auto-rewritten by this script.
PROTECTED_PREFIXES = ("and_os/opt/apps/cg_workspace/",)
PLACEHOLDER_TARGETS = {"", "tbd", "todo", "wip", "n/a", "na", "-", "...", "…", "—", "placeholder"}


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def strip_target(target: str) -> str:
    """Alias/heading stripped, .md dropped (graph_probe semantics)."""
    t = target.split("|", 1)[0].split("#", 1)[0].strip()
    if t.lower().endswith(".md"):
        t = t[:-3]
    return nfc(t)


def build_disk_index(vault_root: str) -> dict:
    """Index of ALL disk files (md + attachments) outside IGNORE_DIRS.

    02.12 (c1): .md files are keyed by STEM (no extension, casefolded)
    because wikilink targets name notes by stem — a bare "Atlas" must
    match the live Atlas.md. Non-md files are keyed by the full
    filename (attachment targets carry the extension).
    """
    index = {}
    for root, dirs, files in os.walk(vault_root):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
        for f in files:
            if f.startswith("."):
                continue
            rel = os.path.relpath(os.path.join(root, f), vault_root)
            if f.lower().endswith(".md"):
                key = nfc(f[:-3]).casefold()
            else:
                key = nfc(f).casefold()
            index.setdefault(key, []).append(rel)
    return index


def build_archive_index() -> dict:
    # Same keying as build_disk_index (02.12, c1): md by stem,
    # non-md by full filename — a stem target must find the archived
    # note.
    index = {}
    if not os.path.isdir(ARCHIVE_ROOT):
        return index
    for root, dirs, files in os.walk(ARCHIVE_ROOT):
        for f in files:
            if f.lower().endswith(".md"):
                key = nfc(f[:-3]).casefold()
            else:
                key = nfc(f).casefold()
            index.setdefault(key, []).append(os.path.relpath(os.path.join(root, f), ARCHIVE_ROOT))
    return index


def classify(target: str, disk_index: dict, archive_index: dict) -> dict:
    t = strip_target(target)
    if t.casefold() in PLACEHOLDER_TARGETS:
        return {"class": "placeholder", "candidate": None}
    # The disk index is keyed by the BASENAME (md: stem, non-md: full
    # filename) — a path-carrying target is looked up by its basename
    # stem, never by the full path (02.12, c1).
    key = os.path.basename(t).casefold()
    hits = disk_index.get(key, [])
    md_hits = [p for p in hits if p.lower().endswith(".md")]
    att_hits = [p for p in hits if not p.lower().endswith(".md")]
    if md_hits:
        if len(md_hits) == 1 and "/" in t:
            # path-carrying target with exactly one visible md file
            # matching its basename -> safe path/case correction.
            return {"class": "unambiguous-fix", "candidate": md_hits[0]}
        if len(md_hits) > 1:
            return {"class": "ambiguous-md", "candidate": md_hits[0]}
        # bare target with a single md hit: graph_probe would have
        # resolved it - report the anomaly, never rewrite.
        return {"class": "single-hit-bare", "candidate": md_hits[0]}
    if att_hits:
        return {"class": "attachment-resolved", "candidate": att_hits[0]}
    if key in archive_index:
        return {"class": "archive", "candidate": "archive/" + archive_index[key][0]}
    return {"class": "dead", "candidate": None}


def apply_fix(source_rel: str, target: str, candidate: str) -> bool:
    """Rewrites [[<target>...]] to [[<candidate>...]] for one source file."""
    path = os.path.join(VAULT_ROOT, source_rel)
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    t = target.split("|", 1)[0].split("#", 1)[0]
    # Match the exact target head inside the brackets, keep alias/heading.
    pattern = re.compile(re.escape("[[" + t) + r"(\]|#|\|)")
    new_text, n = pattern.subn("[[" + candidate + r"\1", text)
    if n == 0:
        return False
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(new_text)
    return True


def main() -> int:
    apply = "--apply" in sys.argv
    graph = _scan_visible_graph(VAULT_ROOT)
    broken = graph["broken_links"]
    disk_index = build_disk_index(VAULT_ROOT)
    archive_index = build_archive_index()

    buckets = {}
    for source, target in broken:
        verdict = classify(target, disk_index, archive_index)
        entry = {"source": source, "target": target, **verdict}
        if verdict["class"] == "unambiguous-fix":
            src_rel = source[len(VAULT_ROOT) + 1:] if source.startswith(VAULT_ROOT) else source
            if src_rel.startswith("and_os/") and not src_rel.startswith(PROTECTED_PREFIXES):
                entry["action"] = "apply" if apply else "planned"
            else:
                entry["action"] = "report-only"
        buckets.setdefault(verdict["class"], []).append(entry)

    for key in sorted(buckets):
        buckets[key].sort(key=lambda e: (e["source"], e["target"]))

    applied = 0
    if apply:
        for e in buckets.get("unambiguous-fix", []):
            if e.get("action") == "apply":
                src_rel = e["source"][len(VAULT_ROOT) + 1:]
                if apply_fix(src_rel, e["target"], e["candidate"]):
                    e["applied"] = True
                    applied += 1
                else:
                    e["applied"] = False

    summary = {k: len(v) for k, v in sorted(buckets.items())}
    os.makedirs(REPORTS_DIR, exist_ok=True)
    with open(REPORT_JSON, "w", encoding="utf-8") as fh:
        json.dump({"total_unresolved": len(broken), "summary": summary,
                   "applied": applied, "buckets": buckets}, fh,
                  ensure_ascii=False, indent=1)

    lines = ["# Wikilink Triage (and_os/bin/wikilink_triage.py)",
             "",
             f"Total unresolved (graph scope): {len(broken)}",
             f"Apply mode: {apply} (applied: {applied})",
             ""]
    for cls, entries in sorted(buckets.items()):
        lines.append(f"## {cls} — {len(entries)}")
        lines.append("")
        for e in entries[:50]:
            extra = f" -> {e['candidate']}" if e.get("candidate") else ""
            act = f" [{e.get('action')}]" if e.get("action") else ""
            # 02.12 (c1): the target is PLAIN TEXT — the report must
            # not create new broken wikilinks of its own.
            lines.append(f"- `{e['source']}` :: {e['target']}{extra}{act}")
        if len(entries) > 50:
            lines.append(f"- … and {len(entries) - 50} more (see JSON)")
        lines.append("")
    with open(REPORT_MD, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))

    print(json.dumps({"total_unresolved": len(broken), "summary": summary,
                      "applied": applied}, ensure_ascii=False))
    print(f"report: {os.path.relpath(REPORT_MD, VAULT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
