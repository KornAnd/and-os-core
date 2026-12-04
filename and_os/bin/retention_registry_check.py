#!/usr/bin/env python3
"""
retention_registry_check — validator for and_os/etc/var_retention.json
(W-FIXPOOL-0312, F-ST-4 from AUDIT_DEEP_2026-12-03).

Rule #72 (Data Growth Bounding) declares one channel per data writer, but
no grid probe ever validated the registry itself. The 03.12 deep audit
measured 38 of 93 patterns that could never match a file under glob
semantics (bare directories, comma/brace multi-paths, literal
<placeholders>, prose). The registry was normalized in the same wave
(version 2.6: one valid glob per channel); this probe pins that invariant
so a future edit cannot silently reintroduce dead channels.

Validation per channel:
  shape      — path is a single glob: no ',' '{' '(' ')' or whitespace;
               angle brackets are allowed ONLY as documented per-session
               layout tokens '<name>' (the devflow_session_state idiom
               pinned by test_var_compact_r17 — the CWD singleton is the
               defect it guards against); any other use is malformed
  bare-dir   — a wildcard-free path must not resolve to an existing
               directory (zone patterns must be written 'dir/**')
  metadata   — Rule #72 fields id/path/writer/classification/limit/
               enforcement present and non-empty
  matches    — informational count of files matched today under the
               walk grammar (W-FIX3: layout tokens count as '*',
               '**' = zero or more segments, dot names visible);
               zero is legitimate for transient/
               on-demand channels (locks, /tmp)

Exit contract:
  exit 0 — no malformed patterns, no missing metadata
  exit 1 — violations found (offenders printed)
  exit 2 — usage/environment error (registry unreadable)
"""

import argparse
import fnmatch
import json
import os
import re
import sys

SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
VAULT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
DEFAULT_REGISTRY = os.path.join(VAULT_ROOT, "and_os", "etc", "var_retention.json")
FORBIDDEN_CHARS = re.compile(r"[,{}()\s]")
ANGLE_RE = re.compile(r"[<>]")
# Documented per-session layout token (the devflow_session_state idiom):
# <session_id>.json — a naming declaration, not a glob. For match
# counting it behaves as '*'.
LAYOUT_TOKEN_RE = re.compile(r"<[A-Za-z_][A-Za-z0-9_]*>")
# A pattern segment containing any of these is a wildcard segment.
GLOB_CHAR_RE = re.compile(r"[*?\[]")
REQUIRED_FIELDS = ("id", "path", "writer", "classification", "limit",
                   "enforcement")


def resolve(pattern):
    """Expand ~ and make vault-relative paths absolute."""
    p = os.path.expanduser(pattern)
    if not os.path.isabs(p):
        p = os.path.join(VAULT_ROOT, p)
    return p


def compile_pattern(pattern):
    """Compile a well-shaped registry pattern into (root_abs, segments).

    W-FIX3 (03.12): the walk-based SSoT matcher that replaced glob.
    root_abs is the literal prefix of the pattern (resolved); segments
    start at the first wildcard segment.

    Segment grammar:
      '**'              zero or more whole path segments
      '*', '?', '[...]' exactly one segment, fnmatch semantics
      literal           exact name
    Dot names are visible to every matcher: glob.glob is blind to
    hidden files AND hidden path components (the 03.12 F-ST-4 residual
    class this matcher closes). Layout tokens <name> behave as '*'.
    """
    p = LAYOUT_TOKEN_RE.sub("*", resolve(pattern))
    parts = p.split(os.sep)
    i = 0
    while i < len(parts) and not GLOB_CHAR_RE.search(parts[i]):
        i += 1
    # root = the character prefix of the (absolute) pattern up to the
    # first wildcard segment (join(*pre) would drop the leading os.sep)
    offset = sum(len(x) + 1 for x in parts[:i])
    root = os.path.normpath(p[:offset].rstrip(os.sep)) or os.sep
    return root, parts[i:]


def _match_segments(segs, rel_parts, i=0, j=0):
    """True if pattern segments segs match the file's relative segments
    rel_parts (recursion depth bounded by the segment count)."""
    if i == len(segs):
        return j == len(rel_parts)
    s = segs[i]
    if s == "**":
        # zero or more whole segments
        for k in range(j, len(rel_parts) + 1):
            if _match_segments(segs, rel_parts, i + 1, k):
                return True
        return False
    if j >= len(rel_parts) or not fnmatch.fnmatchcase(rel_parts[j], s):
        return False
    return _match_segments(segs, rel_parts, i + 1, j + 1)


def walk_match(pattern, file_path):
    """True if file_path matches pattern under the walk grammar (the
    single SSoT matcher for the gate count and --unmatched residual)."""
    root, segs = compile_pattern(pattern)
    f = os.path.abspath(file_path)
    if not segs:
        return f == root and os.path.isfile(f)
    if f != root and not f.startswith(root + os.sep):
        return False
    rel = os.path.relpath(f, root)
    rel_parts = [] if rel == os.curdir else rel.split(os.sep)
    return _match_segments(segs, rel_parts)


_ROOT_WALK_CACHE = {}


def _walk_root_files(root):
    """All regular files under root (one os.walk per root per run)."""
    files = _ROOT_WALK_CACHE.get(root)
    if files is None:
        files = []
        if os.path.isdir(root):
            for r, _dirs, names in os.walk(root):
                for n in names:
                    p = os.path.join(r, n)
                    if os.path.isfile(p):
                        files.append(p)
        files = _ROOT_WALK_CACHE[root] = tuple(files)
    return files


def channel_file_set(ch):
    """The set of files a well-shaped channel pattern matches.

    W-FIX3: walk-based (was glob-based, and therefore blind to dot
    names). The gate's per-channel match count and the --unmatched
    residual reuse this single implementation (same semantics)."""
    pat = ch.get("path")
    if not isinstance(pat, str) or not pat.strip():
        return set()
    if FORBIDDEN_CHARS.search(pat):
        return set()
    if ANGLE_RE.search(pat) and ANGLE_RE.search(LAYOUT_TOKEN_RE.sub("", pat)):
        return set()
    root, segs = compile_pattern(pat)
    if not segs:
        return {root} if os.path.isfile(root) else set()
    out = set()
    for f in _walk_root_files(root):
        rel = os.path.relpath(f, root)
        rel_parts = [] if rel == os.curdir else rel.split(os.sep)
        if _match_segments(segs, rel_parts):
            out.add(f)
    return out


def validate_channel(ch):
    """Return (issues, matched_file_count) for one channel dict.

    issues items: {"id", "path", "reason"} where reason is
    'missing-field:<f>' | 'invalid-shape' | 'bare-dir-needs-globstar'.
    The match count uses the walk matcher (W-FIX3 SSoT).
    """
    issues = []
    cid = str(ch.get("id") or "<no-id>")
    for f in REQUIRED_FIELDS:
        v = ch.get(f)
        if not isinstance(v, str) or not v.strip():
            issues.append({"id": cid, "path": str(ch.get("path")),
                           "reason": "missing-field:%s" % f})
    pat = ch.get("path")
    if not isinstance(pat, str) or not pat.strip():
        return issues, 0
    if FORBIDDEN_CHARS.search(pat):
        issues.append({"id": cid, "path": pat, "reason": "invalid-shape"})
        return issues, 0
    # angle brackets: allowed only as documented <token> layout tokens;
    # any leftover bracket is malformed shape
    if ANGLE_RE.search(pat) and ANGLE_RE.search(LAYOUT_TOKEN_RE.sub("", pat)):
        issues.append({"id": cid, "path": pat, "reason": "invalid-shape"})
        return issues, 0
    if not GLOB_CHAR_RE.search(LAYOUT_TOKEN_RE.sub("*", pat)):
        r = resolve(pat)
        if os.path.isdir(r):
            issues.append({"id": cid, "path": pat,
                           "reason": "bare-dir-needs-globstar"})
        return issues, 1 if os.path.isfile(r) else 0
    return issues, len(channel_file_set(ch))


def collect_unmatched(channels, zone_roots=None):
    """03.12 W-FIX2 (F-ST-4 residual): files inside the var runtime
    zones matched by NO channel pattern. The var zones are the two
    canonical runtime trees (the F-ST-4 audit scope): the home
    ~/.and_os/var/ and the vault and_os/var/. Informational - a
    non-zero residual is the Rule #72 registration gap the fix pool
    exists to close (register the channel, do not gate yet).

    zone_roots is injectable for hermetic tests (default: the two
    canonical runtime trees). The channel matcher is walk-based
    (W-FIX3): dot names (hidden files AND hidden path components) are
    visible to every matcher, so the glob dotfile-blindness residual
    class (vault_shadow `..__*` external-path shadows, the uv pycache
    tree under hidden `.local/`) is no longer forced unmatched - a
    channel that names them now covers them."""
    if zone_roots is None:
        zone_roots = [os.path.expanduser(os.path.join("~", ".and_os",
                                                       "var")),
                      os.path.join(VAULT_ROOT, "and_os", "var")]
    zone_files = set()
    for zroot in zone_roots:
        for root, dirs, _files in os.walk(zroot):
            dirs[:] = [d for d in dirs
                       if d not in ("__pycache__", ".trash")]
            zone_files.update(
                os.path.join(root, f) for f in os.listdir(root)
                if os.path.isfile(os.path.join(root, f)))
    matched = set()
    for ch in channels:
        matched |= channel_file_set(ch)
    unmatched = sorted(zone_files - matched)
    by_dir = {}
    for f in unmatched:
        d = os.path.dirname(f)
        by_dir[d] = by_dir.get(d, 0) + 1
    top = sorted(by_dir.items(), key=lambda kv: -kv[1])[:15]
    return {
        "mode": "unmatched",
        "zone_roots": zone_roots,
        "zone_files": len(zone_files),
        "unmatched_count": len(unmatched),
        "unmatched_by_dir_top15": [{"dir": d, "count": n}
                                   for d, n in top],
        "unmatched_sample": unmatched[:200],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Rule #72 retention-registry shape probe")
    ap.add_argument("--json", action="store_true",
                    help="machine-readable output")
    ap.add_argument("--unmatched", action="store_true",
                    help="informational: var-zone files matched by NO "
                         "channel pattern (the F-ST-4 residual); exit 0")
    ap.add_argument("--registry", default=DEFAULT_REGISTRY,
                    help="path to the registry (default: etc/var_retention.json)")
    args = ap.parse_args(argv)
    try:
        with open(args.registry, encoding="utf-8") as fh:
            reg = json.load(fh)
    except (OSError, ValueError) as e:
        print("ERROR: registry unreadable: %s" % e, file=sys.stderr)
        return 2
    channels = reg.get("channels", [])
    if args.unmatched:
        # Informational mode: the F-ST-4 residual (var-zone files matched
        # by no channel). Never a gate failure (exit 0) - the residual is
        # the registration gap the fix pool closes channel-by-channel.
        result = collect_unmatched(channels)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    malformed = []
    missing_meta = []
    zero_match = []
    total_matched = 0
    for ch in channels:
        issues, n = validate_channel(ch)
        for i in issues:
            if i["reason"].startswith("missing-field:"):
                missing_meta.append(i)
            else:
                malformed.append(i)
        total_matched += n
        if n == 0 and not issues:
            zero_match.append(str(ch.get("id") or "<no-id>"))
    result = {
        "registry": args.registry,
        "version": reg.get("version"),
        "channels_checked": len(channels),
        "malformed_patterns": len(malformed),
        "malformed": malformed,
        "metadata_missing": len(missing_meta),
        "metadata_missing_items": missing_meta,
        "zero_match_count": len(zero_match),
        "zero_match": zero_match,
        "files_matched": total_matched,
    }
    ok = (result["malformed_patterns"] == 0 and result["metadata_missing"] == 0)
    if args.json:
        # machine mode: pure JSON on stdout, status in the exit code
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print("channels: %d | malformed: %d | metadata-missing: %d | "
              "zero-match: %d | files matched: %d"
              % (result["channels_checked"], result["malformed_patterns"],
                 result["metadata_missing"], result["zero_match_count"],
                 result["files_matched"]))
        for m in malformed[:20]:
            print("  MALFORMED: %s :: %s (%s)" % (m["id"], m["path"],
                                                  m["reason"]))
        for m in missing_meta[:20]:
            print("  META-MISSING: %s (%s)" % (m["id"], m["reason"]))
        print("GATE %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
