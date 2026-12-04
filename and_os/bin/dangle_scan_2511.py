#!/usr/bin/env python3
"""
dangle_scan_2511 — persistent CONTEXT.md wikilink dangle scanner (26.11 cleanup wave).

The 25.11 deep audit (s9) ran this scan inline; the cleanup wave GO requires
"0 true dangles" as a machine gate, so the probe is now a stable script with
a strict exit contract:

  exit 0 — true dangles <= --max-true-dangles (default 0)
  exit 1 — true dangles exceed the limit (the offenders are printed)
  exit 2 — usage/environment error

Resolution model (the same one the 25.11 s9 rescan used, which is what made
that pass authoritative): a link target T from a CONTEXT.md at zone Z
resolves when any of these exists:
  <root>/T.md, <root>/T, <Z>/T.md, <Z>/T
Escaped pipes (\\|) are NOT alias separators (the 25.11 false-positive class).
Intentional exceptions (documented, reviewed) live in EXCEPTIONS below with
their rationale — an exception is a decision, not a loophole: it is printed
in the report and stays visible.
"""

import argparse
import os
import re
import sys

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
LINK_RE = re.compile(r"\[\[([^\]|#\\]+)(?:[|\\][^\]]*)?\]\]")
SKIP_SEGMENTS = ("/.trash", "/.venv", "/node_modules", "/Trash", "/.git", "/vault_shadow")

# Reviewed intentional exceptions: (target-substring, rationale).
# A link may legitimately point outside the vault (external spaces) or at a
# concept that has no dedicated note. Each entry must be justified; the scan
# still prints them so the list never grows silently.
EXCEPTIONS = {
    "Lesson 1": "Higgsfield course lesson: the lesson notes are embedded in the parent article (no separate note by design)",
    "Lesson 1 (prompt)": "Higgsfield course lesson: same as above (prompt variant)",
    "wiki-link": "illustrative example inside inline code in the vault-root CONTEXT.md (how to request a file); Obsidian does not render links inside backticks",
}


def scan(root: str):
    dangles = {}
    exceptions_hit = {}
    total = 0
    for dirpath, dirs, files in os.walk(root):
        if any(seg in dirpath for seg in SKIP_SEGMENTS):
            continue
        if "CONTEXT.md" not in files:
            continue
        path = os.path.join(dirpath, "CONTEXT.md")
        zone_dir = os.path.dirname(path)
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            continue
        for m in LINK_RE.finditer(text):
            target = m.group(1).strip()
            if not target or target.startswith("http"):
                continue
            total += 1
            candidates = [
                os.path.join(root, target + ".md"), os.path.join(root, target),
                os.path.join(zone_dir, target + ".md"), os.path.join(zone_dir, target),
            ]
            if any(os.path.exists(c) for c in candidates):
                continue
            # intentional exception?
            if any(target.startswith(k) for k in EXCEPTIONS):
                exceptions_hit.setdefault(target, set()).add(
                    os.path.relpath(path, root))
            else:
                dangles.setdefault(target, set()).add(os.path.relpath(path, root))
    return total, dangles, exceptions_hit


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="CONTEXT.md dangle scanner (machine gate)")
    parser.add_argument("--max-true-dangles", type=int, default=0)
    parser.add_argument("--root", default=VAULT_ROOT)
    args = parser.parse_args(argv)

    total, dangles, exceptions_hit = scan(args.root)
    print(f"links scanned: {total}")
    print(f"true dangles: {len(dangles)}")
    for t in sorted(dangles):
        srcs = sorted(dangles[t])[:3]
        print(f"  DANGLING  {t}  <- {srcs}")
    if exceptions_hit:
        print(f"documented intentional exceptions hit: {len(exceptions_hit)}")
        for t in sorted(exceptions_hit):
            rationale = next((r for k, r in EXCEPTIONS.items() if t.startswith(k)), "?")
            print(f"  EXC  {t}  <- {sorted(exceptions_hit[t])[:3]}  ({rationale})")
    if len(dangles) <= args.max_true_dangles:
        print("GATE PASS")
        return 0
    print("GATE FAIL: true dangles exceed the limit")
    return 1


if __name__ == "__main__":
    sys.exit(main())
