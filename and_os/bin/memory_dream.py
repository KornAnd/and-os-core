#!/usr/bin/env python3
"""
memory_dream.py — R6 Memory Dream: the deterministic nightly consolidator.
Part of AnD os v1.10.0 (and_os/bin/).

The memory layer (sys_cli learn notes in Nero/knowledge/engineers/ + the
Clippings/quick_knowledge_db.json index) accumulates without curation.
This consolidator runs the four-phase dream protocol (guide-analysis R6,
22.11) as a DECLARED daemon-writer (root-manifest registry, Andrei
decision via the approved stage plan; precedent: telemetry_sync_deep_sync /
vfs_sentinel):

  1. Orient       — inventory: index entries per domain, note count,
                    unindexed notes, age range.
  2. Gather Signal — candidates: same-id index duplicates (identical ->
                    merge candidate; divergent -> CONTRADICTION, report
                    only), relative-date phrasing in note bodies (flag,
                    never rewrite).
  3. Consolidate  — apply mode only: remove confirmed-identical duplicate
                    INDEX entries. Notes are never modified or deleted
                    (Rule #53); contradictions are reported, never merged
                    (accuracy gap closed: acts only on textual identity).
  4. Prune & Index (03.12 re-architecture) — four deterministic actions:
                     (a) category repair of learn entries from the note
                     frontmatter domain (legacy path-like / Knowledge_*
                     categories from old imports);
                     (b) prune of DEAD learn references (the source note
                     is gone, Rule #53), scoped to the learn zone by the
                     source wikilink;
                     (c) index the MISSING learn notes from their own
                     metadata (self-heal of the note<->index invariant
                     enforced by quick_verify Phase 7);
                     (d) per-domain cap as a VISIBILITY advisory only:
                     live-note entries are NEVER evicted (the pre-03.12
                     oldest-first eviction orphaned 28 learn notes from
                     the retrievable layer, incident 03.12); forgetting
                     the note corpus is the owner's action (Rule #53).

Transparency gap closed by construction: every apply run appends a
before/after line to the Rule #72 audit trail (and_os/var/
dream_audit.jsonl); the writer rotates the file before append when it
exceeds AUDIT_MAX_LINES or AUDIT_MAX_BYTES (in-code enforcement).

Concurrency: and_os/var/dream.lock (pid + timestamp), created atomically
with O_CREAT|O_EXCL (audit C-02, 23.11): a live lock blocks the run
(status=locked); a stale lock (dead pid / expired ts) is cleared and the
acquire retried. DRY-RUNS ARE LOCK-FREE (C-03): they mutate nothing, so
they never create, clear or release the lock and can never block (or be
blocked by) an apply run. The lock is released in a finally block.

Safety: DRY-RUN IS THE DEFAULT. Only --apply writes. Dry-run mutates
nothing, writes no audit and creates no lock. Apply-mode db writes are
atomic (C-01): temp file + JSON re-validation + os.replace, so a crash
never leaves a truncated quick_knowledge_db.json behind.

Usage:
  python3 memory_dream.py              # dry-run, JSON report to stdout
  python3 memory_dream.py --apply      # write mode (cron passes this)
  python3 memory_dream.py --apply --domain testdom --cap 100
"""

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time

sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SCRIPT_DIR, os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))):
    if _p not in sys.path:
        sys.path.insert(0, _p)

VAULT_ROOT_DEFAULT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
QUICK_DB_REL = os.path.join("Clippings", "quick_knowledge_db.json")
ENGINEERS_REL = os.path.join("Nero", "knowledge", "engineers")
LOCK_REL = os.path.join("and_os", "var", "dream.lock")
AUDIT_REL = os.path.join("and_os", "var", "dream_audit.jsonl")

DEFAULT_CAP = 200      # per-domain visibility threshold (advisory only, 03.12)
AUDIT_MAX_LINES = 1000
AUDIT_MAX_BYTES = 1024 * 1024  # 1 MB
LOCK_MAX_AGE_SEC = 24 * 3600
LOCK_MAX_ATTEMPTS = 3   # O_EXCL acquire retries after a stale-clear (C-02)
LOCK_CREATION_GRACE_SEC = 5  # unformed-lock grace: create -> payload window (C-02)

# The learn zone (sys_cli learn notes): the note is the SSoT (Rule #55),
# the index entry is its retrievable projection (Rule #13). An entry
# belongs to the learn zone when its source wikilink points into
# Nero/knowledge/engineers/; entries of other zones (Clippings /
# BookStack / ...) and legacy entries without a source are out of scope.
LEARN_SOURCE_RE = re.compile(r"Nero/knowledge/engineers/([^|]*?\.md)")
# The sys_cli learn --domain enum (kernel reference, kept in sync).
LEARN_DOMAINS = ("blender", "comfyui", "davinci", "swift", "xcode",
                 "core", "user", "story", "article", "process", "finance")
# The meta date line of a learn note body (RU word as \u escapes, Rule #3).
DATE_META_RE = re.compile(
    r"^>[ \t]*\*\*\u0414\u0430\u0442\u0430\*\*:.+$", re.MULTILINE)

# R6 (W-PATH-AUDIT-1211, 11.12): the learn-note header boilerplate is noise
# as a recall summary — 200/514 live index entries projected it verbatim
# (the meta date line + the 'extracted by the automatic compiler' context
# line), burning recall slots (audit S7). BOILERPLATE_SUMMARY_RE flags
# such summaries for the phase-4e repair; _index_entry_from_note never
# selects them anymore (it extracts the 'Verified Solution' section).
# The RU patterns below are \u escapes (Rule #3 zero-Cyrillic invariant).
BOILERPLATE_SUMMARY_RE = re.compile(
    r"\*\*\u0414\u0430\u0442\u0430\*\*|\u0420\u0435\u0448\u0435\u043d\u0438\u0435 "
    r"\u0438\u0437\u0432\u043b\u0435\u0447\u0435\u043d\u043e")
# Section 2 header of the learn template: the real essence.
SOLUTION_SECTION_RE = re.compile(
    r"^##\s*2[\.\)]?\s*\u0412\u0435\u0440\u0438\u0444\u0438\u0446\u0438\u0440\u043e"
    r"\u0432\u0430\u043d\u043d\u043e\u0435\s+\u0420\u0435\u0448\u0435\u043d\u0438"
    r"\u0435\s*$", re.MULTILINE)

# Relative-date phrasing: flagged for human review, never rewritten.
# The note corpus is RU, so the pattern must match Russian stems; they are
# kept as \u escapes to honor the Rule #3 zero-Cyrillic source invariant.
# Stems: yesterday | today | tomorrow | "on this week..." | "past..."
RU_RELATIVE_STEMS = (
    "\u0432\u0447\u0435\u0440\u0430"
    "|\u0441\u0435\u0433\u043e\u0434\u043d\u044f"
    "|\u0437\u0430\u0432\u0442\u0440\u0430"
    "|\u043d\u0430 \u044d\u0442\u043e\u0439 \u043d\u0435\u0434\u0435\u043b\\w*"
    "|\u043f\u0440\u043e\u0448\u043b\\w*"
)
RELATIVE_DATE_RE = re.compile(
    r"\b(yesterday|today|tomorrow|this (week|month|morning)|last (week|night))\b"
    r"|\b(" + RU_RELATIVE_STEMS + r")\b",
    re.IGNORECASE,
)


def _read_db(db_path):
    """Returns (articles, shape) where shape is 'dict' or 'list'."""
    with open(db_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict) and isinstance(data.get("articles"), list):
        return data["articles"], "dict"
    if isinstance(data, list):
        return data, "list"
    raise ValueError(f"unrecognized quick db shape in {db_path}")


def _trash_note(path: str, sys_cli: str) -> bool:
    """Rule #53: the registered trash channel, LOUD on failure.

    The canary sweep (4a-sweep, M-M4) uses it — a note that cannot be
    trashed is reported, never silently left (the house loud-failure
    idiom, shared shape with telemetry_sync_deep_sync._trash_logged)."""
    res = subprocess.run([sys.executable, sys_cli, "trash", path],
                         capture_output=True, text=True)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[-200:]
        print(f"[memory_dream] trash failed for {path} "
              f"(rc={res.returncode}): {detail}", file=sys.stderr)
        return False
    return True


def _write_db(db_path, articles, shape):
    """Atomic db write — delegates to the shared quick_db_io helper
    (audit M-M5, 13.14: the C-01 idiom that used to live here is now
    the single source for ALL quick_db writers — canary, learner and
    dream). Payload shape is this writer's concern; the atomicity
    contract (temp+fsync+revalidate+replace, loud orphan cleanup) is
    the helper's."""
    if shape == "dict":
        payload = {"articles": articles, "total_count": len(articles)}
    else:
        payload = articles
    _syspath = os.path.dirname(os.path.abspath(__file__))
    if _syspath not in sys.path:
        sys.path.insert(0, _syspath)
    from quick_db_io import write_quick_db
    write_quick_db(db_path, payload)


def _learn_source_stem(entry):
    """The learn-note stem an index entry references, or None.

    The learn-zone marker is the source wikilink pointing into
    Nero/knowledge/engineers/. Entries of other zones (Clippings /
    BookStack / ...) and legacy entries without a source are OUT of
    the learn-zone scope: they are never pruned or repaired (safe
    default: never touch what cannot be resolved)."""
    m = LEARN_SOURCE_RE.search(str(entry.get("source", "") or ""))
    if not m:
        return None
    return m.group(1)[:-3]


def _frontmatter_value(vault_root, stem, field):
    """One scalar frontmatter value of a learn note, or None.

    Deterministic by construction: the learn-note frontmatter is
    machine-written by sys_cli learn at the top of the file, so only
    the head is read and the first `field: value` line inside the
    block wins."""
    note = os.path.join(vault_root, ENGINEERS_REL, stem + ".md")
    try:
        with open(note, "r", encoding="utf-8") as fh:
            head = fh.read(4096)
    except OSError:
        return None
    if not head.startswith("---"):
        return None
    end = head.find("\n---", 3)
    block = head[:end] if end != -1 else head
    m = re.search(r"^%s:[ \t]*(\S+)[ \t]*$" % field, block,
                  re.MULTILINE)
    return m.group(1) if m else None


def _frontmatter_tags(vault_root, stem):
    """The frontmatter tags list of a learn note ([] when absent)."""
    note = os.path.join(vault_root, ENGINEERS_REL, stem + ".md")
    try:
        with open(note, "r", encoding="utf-8") as fh:
            head = fh.read(4096)
    except OSError:
        return []
    if not head.startswith("---"):
        return []
    end = head.find("\n---", 3)
    block = head[:end] if end != -1 else head
    tags, in_tags = [], False
    for line in block.splitlines():
        if re.match(r"^tags:[ \t]*$", line):
            in_tags = True
            continue
        if in_tags:
            m = re.match(r"^[ \t]+-[ \t]*(.+?)[ \t]*$", line)
            if m:
                tags.append(m.group(1))
                continue
            in_tags = False
    return tags


def _index_entry_from_note(vault_root, stem):
    """Deterministic index entry for an unindexed learn note.

    The 'Index' half of 'Prune & Index', restored 03.12: the note is
    the SSoT (Rule #55), the entry is a projection of its own
    metadata — id/filename = note stem, title from the first H1,
    category from the frontmatter domain (learn enum, 'core' fallback
    = the sys_cli learn default), summary from the meta date line
    (first body line fallback), tags from the frontmatter, source =
    the note wikilink. Mirrors the sys_cli learn entry shape, so
    dream-indexed and learn-indexed notes are indistinguishable to
    quick_verify Phase 7 and sys_cli find."""
    note = os.path.join(vault_root, ENGINEERS_REL, stem + ".md")
    try:
        with open(note, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        text = ""
    h1 = re.search(r"^#[ \t]+(.+?)[ \t]*$", text, re.MULTILINE)
    title = h1.group(1).strip() if h1 else stem
    domain = _frontmatter_value(vault_root, stem, "domain")
    if domain not in LEARN_DOMAINS:
        domain = "core"
    # R6 (11.12): the summary is the ESSENCE — the 'Verified Solution'
    # section content — never the header boilerplate (meta date line /
    # 'extracted-by-the-compiler' context line). Pre-R6 the meta line was
    # the first choice and 200/514 index entries became boilerplate (S7).
    summary = ""
    sol = SOLUTION_SECTION_RE.search(text)
    if sol:
        tail = text[sol.end():]
        nxt = re.search(r"^##\s", tail, re.MULTILINE)
        if nxt:
            tail = tail[:nxt.start()]
        for line in tail.splitlines():
            s = line.strip().lstrip("-* ").strip()
            if not s or s in ("---", "***"):
                continue
            if BOILERPLATE_SUMMARY_RE.search(s):
                continue
            summary = s[:300]
            break
    if not summary:
        # fallback: first meaningful body line that is not boilerplate
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith(("#", ">", "---", "|")):
                continue
            if BOILERPLATE_SUMMARY_RE.search(s):
                continue
            summary = s[:300]
            break
    return {
        "id": stem,
        "title": title,
        "summary": summary,
        "category": domain,
        "filename": stem,
        "tags": _frontmatter_tags(vault_root, stem),
        "competence": "",
        "tasks": "",
        "skill": "",
        "target_audience": "",
        "source": "[[%s/%s.md|%s]]" % (ENGINEERS_REL, stem, stem),
    }


def _pid_alive(pid):
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _is_lock_live(payload):
    """True when the lock is held by a live process with a fresh timestamp.
    An unreadable/undated payload is NOT live (it is stale and clearable)."""
    if not isinstance(payload, dict):
        return False
    try:
        pid = int(payload.get("pid", -1))
    except (TypeError, ValueError):
        return False
    if not _pid_alive(pid):
        return False
    ts = payload.get("ts", "")
    if not ts:
        return True
    try:
        epoch = time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%S"))
        return (time.time() - epoch) < LOCK_MAX_AGE_SEC
    except ValueError:
        return True


def _lock_acquire(var_dir):
    """Returns (acquired: bool, info: dict).

    Atomic creation via O_CREAT|O_EXCL (audit C-02, 23.11): the old
    check-then-write race let two parallel runs both believe they held the
    lock. A stale lock (dead pid / expired ts / unreadable payload) is
    cleared and the acquisition retried, bounded by LOCK_MAX_ATTEMPTS;
    losing the stale-clear race means another run now holds a live lock ->
    blocked. The winner's payload is written through the O_EXCL fd."""
    lock_path = os.path.join(var_dir, os.path.basename(LOCK_REL))
    info = {"path": lock_path, "stale_removed": False}
    os.makedirs(var_dir, exist_ok=True)
    for _attempt in range(LOCK_MAX_ATTEMPTS):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            raw = None
            try:
                with open(lock_path, "r", encoding="utf-8") as fh:
                    raw = fh.read()
            except OSError:
                raw = None
            payload = None
            if raw is not None and raw.strip():
                try:
                    payload = json.loads(raw)
                except ValueError:
                    payload = None
            if payload is None:
                # Unformed lock (empty or corrupt): either a live creator
                # still between O_EXCL and the payload write (grace window:
                # treat as live — clearing it here is the double-acquire
                # race), or a crashed creator (older than the grace: clear).
                try:
                    fresh = (time.time() - os.path.getmtime(lock_path)) < LOCK_CREATION_GRACE_SEC
                except OSError:
                    fresh = True
                if fresh:
                    return False, info
                try:
                    os.remove(lock_path)
                    info["stale_removed"] = True
                except OSError:
                    return False, info
                continue
            if _is_lock_live(payload):
                return False, info
            # dead pid / expired ts -> stale, clear and retry
            try:
                os.remove(lock_path)
                info["stale_removed"] = True
            except OSError:
                # lost the stale-clear race: another run now owns the lock
                return False, info
            continue
        except OSError:
            return False, info
        try:
            fst = os.fstat(fd)
        except OSError:
            os.close(fd)
            return False, info
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(),
                           "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                           "host": socket.gethostname()}, fh)
        except OSError:
            # the fd-opened file exists but carries no valid payload:
            # remove our half-creation and retry
            try:
                os.remove(lock_path)
            except OSError:
                return False, info
            continue
        # Winner verification: the path must still resolve to OUR inode. A
        # stale-clearer racing a pathologically slow writer could have
        # deleted and re-created the file; our write would then sit on an
        # unlinked inode and we must not claim the lock.
        try:
            st = os.stat(lock_path)
        except OSError:
            return False, info
        if (st.st_dev, st.st_ino) != (fst.st_dev, fst.st_ino):
            return False, info
        info["pid"] = os.getpid()
        return True, info
    return False, info


def _lock_release(var_dir, report=None):
    """Releases the lock. A failed release is recorded, never silent: the
    next start clears it via the dead-pid stale path (self-healing)."""
    lock_path = os.path.join(var_dir, os.path.basename(LOCK_REL))
    if os.path.exists(lock_path):
        try:
            os.remove(lock_path)
        except OSError as err:
            if report is not None:
                report["errors"].append(f"lock release failed: {err}")


def _audit_rotate(audit_path):
    """Writer-side cap (Rule #72): rotate BEFORE append when the file is at
    or over the limit (audit C-04, 23.11). The old `>` comparison let the
    file grow to AUDIT_MAX_LINES + 1; with `>=`, after the following append
    the file never exceeds the cap."""
    if not os.path.exists(audit_path):
        return False
    try:
        size = os.path.getsize(audit_path)
        with open(audit_path, "r", encoding="utf-8") as fh:
            lines = sum(1 for _ in fh)
    except OSError:
        return False
    if size >= AUDIT_MAX_BYTES or lines >= AUDIT_MAX_LINES:
        try:
            os.replace(audit_path, audit_path + ".1")
            return True
        except OSError:
            return False
    return False


def _audit_append(audit_path, line):
    os.makedirs(os.path.dirname(audit_path), exist_ok=True)
    _audit_rotate(audit_path)
    with open(audit_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")


def run_dream(vault_root=None, apply=False, domain=None, cap=DEFAULT_CAP):
    """Runs the four-phase dream. Returns the report dict (JSON-serializable)."""
    root = vault_root or VAULT_ROOT_DEFAULT
    db_path = os.path.join(root, QUICK_DB_REL)
    var_dir = os.path.join(root, "and_os", "var")
    audit_path = os.path.join(var_dir, os.path.basename(AUDIT_REL))
    report = {
        "status": "error",
        "mode": "apply" if apply else "dry-run",
        "lock": {},
        "orient": {},
        "gather": {"index_duplicates": [], "contradictions": [],
                   "relative_date_notes": []},
        "consolidate": {"removed_entries": 0, "kept_ids": [],
                        "contradictions_reported": 0},
"prune": {"evicted": 0, "evicted_ids": [], "by_domain": {},
                  "indexed": [], "recategorized": [],
                  "pruned_orphans": [], "cap_advisory": {},
                  "canary_orphans": [], "canary_trashed": []},
        "audit": {"path": audit_path, "written": False, "rotated": False},
        "errors": [],
    }

    if apply:
        acquired, lock_info = _lock_acquire(var_dir)
        report["lock"] = lock_info
        if not acquired:
            report["status"] = "locked"
            report["errors"].append("another dream run holds the lock")
            return report
    else:
        # Dry-run performs NO mutation (the db write is apply-only and the
        # audit is apply-only), so it needs no mutual exclusion: it must not
        # create, clear or release the lock (audit C-03, 23.11) — a read-only
        # pass must never block, or interfere with, a concurrent apply. The
        # atomic db write (C-01) guarantees a concurrent apply can never
        # expose a partially written file to this reader.
        acquired = False
        report["lock"] = {"skipped": "dry-run (no mutations)"}
    try:
        if not os.path.exists(db_path):
            report["errors"].append(f"quick db not found: {db_path}")
            return report
        try:
            articles, shape = _read_db(db_path)
        except (OSError, ValueError) as err:
            report["errors"].append(f"quick db unreadable: {err}")
            return report

        # --- Phase 1: Orient ---
        domains = {}
        for e in articles:
            cat = str(e.get("category", "?"))
            domains[cat] = domains.get(cat, 0) + 1
        engineers_dir = os.path.join(root, ENGINEERS_REL)
        notes = []
        if os.path.isdir(engineers_dir):
            notes = sorted(f for f in os.listdir(engineers_dir)
if f.endswith(".md") and not f.startswith("."))
        known_ids = {str(e.get("id", "")) for e in articles}
        known_files = {str(e.get("filename", "")) for e in articles}
        unindexed = [n for n in notes
                     if n[:-3] not in known_ids and n[:-3] not in known_files]
        report["orient"] = {
            "entries": len(articles),
            "domains": domains,
            "notes": len(notes),
            "unindexed_notes": unindexed,
        }

        # --- Phase 2: Gather Signal ---
        groups = {}
        for idx, e in enumerate(articles):
            groups.setdefault(str(e.get("id", "")), []).append(idx)
        dup_ids, contradictions = [], []
        for eid, idxs in groups.items():
            if len(idxs) < 2:
                continue
            members = [articles[i] for i in idxs]
            same = len({(str(m.get("title", "")), str(m.get("summary", "")))
                        for m in members}) == 1
            (dup_ids if same else contradictions).append(eid)
        report["gather"]["index_duplicates"] = sorted(dup_ids)
        report["gather"]["contradictions"] = sorted(contradictions)
        if os.path.isdir(engineers_dir):
            for name in notes:
                try:
                    with open(os.path.join(engineers_dir, name),
                              "r", encoding="utf-8") as fh:
                        body = fh.read(8192)
                except OSError:
                    continue
                if RELATIVE_DATE_RE.search(body):
                    report["gather"]["relative_date_notes"].append(name)

        # --- Phase 3: Consolidate (apply only, confirmed-identical only) ---
        removed, removed_ids, kept_ids = 0, [], []
        if apply:
            # M-M1 (audit 13.14): the indices were popped ASCENDING from
            # the live list — each pop shifts the later indices, so the
            # second pop removed the WRONG (live) entry, and 3+
            # contiguous dups ran off the end (IndexError killed the
            # nightly run). The removal set is now computed against the
            # ORIGINAL indices first and applied as ONE rebuild.
            removal_idx = set()
            for eid in sorted(dup_ids):
                idxs = groups.get(eid, [])
                keep_idx = idxs[0]
                removal_idx.update(idxs[1:])
                # The removed entries' own ids (the pre-fix list carried
                # the KEPT id once per pop — mislabelled by name).
                removed_ids.extend(
                    str(articles[i].get("id", "")) for i in sorted(idxs[1:]))
                kept_ids.append(str(articles[keep_idx].get("id", "")))
            if removal_idx:
                articles[:] = [a for i, a in enumerate(articles)
                               if i not in removal_idx]
                removed = len(removal_idx)
            report["consolidate"]["removed_entries"] = removed
            report["consolidate"]["kept_ids"] = kept_ids
            report["consolidate"]["contradictions_reported"] = len(contradictions)
            if removed:
                _write_db(db_path, articles, shape)
            # re-read the groups after mutation for phase 4
            groups = {}
            for idx, e in enumerate(articles):
                groups.setdefault(str(e.get("id", "")), []).append(idx)

        # --- Phase 4: Prune & Index (03.12 re-architecture) ---
        # The pre-03.12 per-domain cap evicted the OLDEST index entries
        # of LIVE notes: the note (the SSoT, Rule #55) stayed on disk
        # while its index entry — the only retrievable layer
        # (Rule #13) — was dropped, breaking the note<->index
        # invariant that quick_verify Phase 7 enforces (incident 03.12:
        # 28 learn notes unfindable). All four actions below are
        # COMPUTED in both modes; the MUTATIONS are apply-only, so the
        # dry-run stays non-mutating (C-03) while reporting the plan.
        evicted = []  # legacy field (cap eviction retired 03.12; empty)
        # 4a: prune DEAD learn references (source note gone, Rule #53).
        # Scoped to the learn zone by the source wikilink: other-zone
        # entries (Clippings / BookStack / ...) and unresolvable legacy
        # entries (no source) are never touched (safe default).
        pruned_orphans = []
        if apply:
            keep = []
            for e in articles:
                stem = _learn_source_stem(e)
                if stem is not None and not os.path.exists(
                        os.path.join(root, ENGINEERS_REL, stem + ".md")):
                    pruned_orphans.append(str(e.get("id", "")))
                    continue
                keep.append(e)
            articles = keep
        # 4a-sweep (M-M4, 15.12 — the daemon-writers registry
        # follow-up, declared at the repo-root agent doc): ORPHAN
        # CANARY notes. A canary that crashed between
        # store and cleanup leaves its note in the learn zone — 4a
        # prunes the REVERSE direction (dead index references to gone
        # notes), so the residue accumulated. Detection is
        # content-scoped (the ANDOS_CANARY_ token in the head of the
        # file — naming-agnostic). The AGE is the whole discriminator:
        # a canary in flight is seconds old (store->retrieve->cleanup),
        # so anything older than the 1h guard is crash residue —
        # whether or not its index entry survived the crash (the index
        # side is then reclaimed by the NEXT run's 4a, eventual
        # consistency). A --keep debug note is undeclared residue in
        # the declared zone by definition. Apply-only like the rest
        # of the phase; the trash channel is registered (Rule #53),
        # loud on failure.
        canary_orphans = []
        canary_trashed = []
        engineers_dir = os.path.join(root, ENGINEERS_REL)
        if os.path.isdir(engineers_dir):
            sys_cli = os.path.join(root, "and_os", "bin", "sys_cli.py")
            now_ts = time.time()
            for fn in sorted(os.listdir(engineers_dir)):
                if not fn.endswith(".md"):
                    continue
                path = os.path.join(engineers_dir, fn)
                try:
                    if now_ts - os.path.getmtime(path) < 3600:
                        continue  # race guard: a canary in flight
                    with open(path, encoding="utf-8",
                              errors="ignore") as fh:
                        head = fh.read(4096)
                except OSError:
                    continue
                if "ANDOS_CANARY_" not in head:
                    continue
                canary_orphans.append(fn)
                if apply and _trash_note(path, sys_cli):
                    canary_trashed.append(fn)
        report["prune"]["canary_orphans"] = canary_orphans
        report["prune"]["canary_trashed"] = canary_trashed
        # 4b: repair legacy categories from the note frontmatter domain
        # (path-like / Knowledge_* categories written by old imports).
        recategorized = []
        repair_cat = {}
        for idx, e in enumerate(articles):
            stem = _learn_source_stem(e)
            if stem is None:
                continue
            if str(e.get("category", "")) in LEARN_DOMAINS:
                continue
            fm = _frontmatter_value(root, stem, "domain")
            if fm is None:
                continue
            repair_cat[idx] = fm
            recategorized.append(stem)
            if apply:
                e["category"] = fm
        # 4c: index the MISSING learn notes from their own metadata
        # (self-heal; the 'Index' half the phase was always named for).
        indexed = []
        known_ids = {str(e.get("id", "")) for e in articles}
        known_files = {str(e.get("filename", "")) for e in articles}
        for name in notes:
            stem = name[:-3]
            if stem in known_ids or stem in known_files:
                continue
            if apply:
                articles.append(_index_entry_from_note(root, stem))
                known_ids.add(stem)
            indexed.append(stem)
        # 4e: repair boilerplate summaries (R6, W-PATH-AUDIT-1211 11.12):
        # learn-sourced entries whose summary was projected from the note
        # HEADER boilerplate (the pre-R6 _index_entry_from_note chose the
        # meta date line — 200/514 live entries, audit S7) are re-projected
        # from the note (the SSoT) with the new essence extraction.
        summaries_repaired = []
        for idx, e in enumerate(articles):
            stem = _learn_source_stem(e)
            if stem is None:
                continue
            cur = str(e.get("summary", ""))
            if not (BOILERPLATE_SUMMARY_RE.search(cur)
                    or not cur.strip()):
                continue
            fresh = _index_entry_from_note(root, stem).get("summary", "")
            if fresh and fresh != cur:
                summaries_repaired.append(stem)
                if apply:
                    e["summary"] = fresh
        # 4d: per-domain cap as a VISIBILITY advisory (no eviction).
        # Counts the projected post-repair category so dry-run and apply
        # surface the same plan.
        cap_advisory = {}
        cat_counts = {}
        for idx, e in enumerate(articles):
            cat = repair_cat.get(idx, str(e.get("category", "?")))
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
        for cat in sorted(cat_counts):
            if domain and cat != domain:
                continue
            if cat_counts[cat] > cap:
                cap_advisory[cat] = cat_counts[cat]
        if apply and (indexed or recategorized or pruned_orphans
                      or summaries_repaired):
            _write_db(db_path, articles, shape)
        report["prune"]["evicted"] = len(evicted)
        report["prune"]["evicted_ids"] = evicted
        report["prune"]["indexed"] = indexed
        report["prune"]["recategorized"] = recategorized
        report["prune"]["summaries_repaired"] = summaries_repaired
        report["prune"]["pruned_orphans"] = pruned_orphans
        report["prune"]["cap_advisory"] = cap_advisory

        # --- Transparency: audit trail (apply runs only) ---
        if apply:
            # explicit, honest before/after line (transparency gap closure)
            line = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "mode": "apply",
                "vault": os.path.basename(os.path.abspath(root)),
                "before_entries": report["orient"]["entries"],
                "after_entries": len(articles),
                "removed": removed_ids,
                "evicted": evicted,
                "indexed": indexed,
                "recategorized": recategorized,
                "summaries_repaired": summaries_repaired,
                "pruned_orphans": pruned_orphans,
                "cap_advisory": cap_advisory,
                "contradictions": report["gather"]["contradictions"],
                "relative_dates": report["gather"]["relative_date_notes"],
                "unindexed": report["orient"]["unindexed_notes"],
                "errors": list(report["errors"]),
            }
            report["audit"]["rotated"] = _audit_rotate(audit_path)
            _audit_append(audit_path, line)
            report["audit"]["written"] = True

        report["status"] = "ok"
        return report
    finally:
        # release only a lock WE hold: the blocked branch (status=locked)
        # must never remove another run's live lock
        if acquired:
            _lock_release(var_dir, report)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="R6 memory dream: deterministic four-phase consolidator "
                    "of the learn-notes index (dry-run by default)")
    parser.add_argument("--apply", action="store_true",
                        help="write mode (default: dry-run, no mutations)")
    parser.add_argument("--domain", default=None,
                        help="limit the prune cap to one category")
    parser.add_argument("--cap", type=int, default=DEFAULT_CAP,
help=f"per-domain visibility threshold: exceeding it is reported, never evicted (default {DEFAULT_CAP})")
    parser.add_argument("--vault-root", default=None,
                        help="alternate vault root (tests)")
    args = parser.parse_args()
    res = run_dream(vault_root=args.vault_root, apply=args.apply,
                    domain=args.domain, cap=args.cap)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["status"] == "ok" else 1)


if __name__ == "__main__":
    main()
