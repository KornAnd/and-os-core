"""Architecture Depth Probe (Wave B, 27.11, session dev_1795804477570).

Machine measurement of the deep-module / narrow-interface philosophy
(Ousterhout, *A Philosophy of Software Design*), after the deslop-please
pattern (MIT) - see Nero/ai/docs/DESLOP_PLEASE_ARCH_ANALYSIS_2026-11-27.md.

B1 scope (AST-native, zero new dependencies):
  - import-cycle   : Tarjan SCC over the resolved import graph (>1 module, or self-loop)
  - long-file      : a file past MOST_LINES holds parts that want files of their own
  - wide-directory : a directory past MOST_MEMBERS is searched, not read

B2 (next step) adds shallow-module and the file-based ratchet allowlist
(`and_os/etc/arch_allowlist.json`, Rule #72 channel registered in B3).

Thresholds are named constants with the cited justification, not magic numbers
(dev-flow standard, Gate Adoption pattern). The probe is read-only on the tree.
"""
import ast
import json
import os
import sys
from typing import Collection, Dict, Iterable, List, Set, Tuple

from and_os.lib.health_grid import BaseProbeResult

# Past 2,000 lines a file holds parts that want files of their own
# (deslop-please layout threshold, adopted).
MOST_LINES = 2000

# Past 15 names a listing is searched rather than read (deslop-please layout
# threshold, adopted).
MOST_MEMBERS = 15

# A module's interface is what a reader must learn; past 7 items a listing
# is searched rather than read (Miller 1956, "Seven, Plus or Minus Two").
HELD_IN_MIND = 7

# A module is shallow when it shows at least as much as it hides: the
# benefit of not learning its internals is negated by the cost of its
# interface (Ousterhout break-even, deslop-please constant, adopted).
BREAK_EVEN = 1

# Root-relative module names exempt from shallow-module by design: the bus
# facade is the one documented wide surface (dev-flow deep-module criterion
# exception, recorded here as code, not prose).
SHALLOW_EXEMPT_MODULES = {"bin.sys_cli"}

# Rule #72: the writer-side cap, in code, before the first allowlist write.
# The ratchet must stay auditable: 200 frozen debts is already a triage
# failure, not a registry.
ALLOWLIST_MAX_ENTRIES = 200

# Relative to the and_os/ scan root (B3 registers the channel in
# var_retention.json and seeds the file).
ALLOWLIST_DEFAULT_REL = os.path.join("etc", "arch_allowlist.json")

# Directory names exempt from wide-directory by design: flat test registries
# are intentionally one-level (test discovery), matching the deslop port's
# "test fixtures are not read" scope rule.
WIDE_DIR_EXEMPT_NAMES = {"tests"}

# Root-relative directory paths exempt from wide-directory by design:
# and_os/bin is the flat CLI dispatcher registry (the bus facade surface -
# documented exception per the dev-flow deep-module criterion).
WIDE_DIR_EXEMPT_RELPATHS = {"bin"}

# Scan-scope exclusions, same class as clean_code_probe: state dirs, build
# artifacts and test trees are not architectural production code.
SCOPE_EXCLUDES = {
    ".venv", "venv", "__pycache__", "var", "checkpoints",
    "vault_shadow", "backups", "tests", ".trash",
}

# The probe's scan root is <vault>/and_os, so absolute imports written as
# `from and_os.lib import x` resolve inside the root without the prefix.
_ANDOS_PREFIX = "and_os."


def detect_cycles(edges: Dict[str, Collection[str]]) -> List[Tuple[str, ...]]:
    """Iterative Tarjan SCC over a module->modules edge map.

    Returns the strongly connected components of size > 1 (plus self-loops),
    each as a sorted tuple, sorted deterministically. An iterative walk on
    purpose: the and_os import graph has thousands of edges and the default
    recursion limit would not survive it.
    """
    nodes: Set[str] = set(edges)
    for targets in edges.values():
        nodes.update(targets)

    counter = 0
    index: Dict[str, int] = {}
    lowlink: Dict[str, int] = {}
    on_stack: Set[str] = set()
    stack: List[str] = []
    sccs: List[Tuple[str, ...]] = []

    for start in sorted(nodes):
        if start in index:
            continue
        counter += 1
        index[start] = lowlink[start] = counter
        stack.append(start)
        on_stack.add(start)
        work: List[Tuple[str, Iterable[str]]] = [(start, sorted(edges.get(start, ())))]
        while work:
            node, it = work[-1]
            advanced = False
            for succ in it:
                if succ not in index:
                    counter += 1
                    index[succ] = lowlink[succ] = counter
                    stack.append(succ)
                    on_stack.add(succ)
                    work.append((succ, sorted(edges.get(succ, ()))))
                    advanced = True
                    break
                if succ in on_stack:
                    lowlink[node] = min(lowlink[node], index[succ])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index[node]:
                comp: List[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    comp.append(member)
                    if member == node:
                        break
                if len(comp) > 1 or node in edges.get(node, ()):
                    sccs.append(tuple(sorted(comp)))
    return sorted(sccs)


def _py_files(root: str) -> List[str]:
    """Root-relative .py paths under root, scan-scope excludes applied."""
    found: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SCOPE_EXCLUDES]
        for name in filenames:
            if name.endswith(".py"):
                found.append(os.path.relpath(os.path.join(dirpath, name), root))
    return sorted(found)


def _resolve(target: str, modules: Set[str], files: Set[str]) -> str:
    """Resolve a dotted name to a module inside the root, or '' when outside.

    A target is a module when `<target>.py` exists, or a package when
    `<target>/__init__.py` exists. The `and_os.` prefix is stripped first:
    the root IS the and_os directory.
    """
    candidates = [target]
    if target.startswith(_ANDOS_PREFIX):
        candidates.append(target[len(_ANDOS_PREFIX):])
    for cand in candidates:
        if cand in modules:
            return cand
        if cand.replace(".", "/") + "/__init__.py" in files:
            return cand
    return ""


def _dotted_prefix(rel_path_no_ext: str) -> str:
    """`lib/p/foo` (no extension) -> `lib.p.foo`."""
    return rel_path_no_ext.replace(os.sep, ".")


def _module_key(rel_path_no_ext: str) -> str:
    """Dotted module key; a package's `__init__` IS the package.

    `lib/health_grid/__init__` is keyed `lib.health_grid`, not
    `lib.health_grid.__init__`: import resolution targets the package
    key, and the mismatch is exactly what hid the `__init__`-level cycle
    (F5 07.12: health_grid/__init__ <-> clean_code_probe stayed invisible
    while the node key carried the `.__init__` suffix). Level arithmetic
    for relative imports keeps the raw prefix (_parent_pkg).
    """
    key = rel_path_no_ext.replace(os.sep, ".")
    if key == "__init__":
        return ""
    if key.endswith(".__init__"):
        key = key[: -len(".__init__")]
    return key


def _parent_pkg(rel_path: str, level: int) -> str:
    """The dotted package `level` levels above the importing module.

    `lib/p/foo` with level 1 -> `lib.p`; level 2 -> `lib`; level 3 -> ''.
    """
    parts = _dotted_prefix(rel_path).split(".")
    cut = len(parts) - level
    if cut <= 0:
        return ""
    return ".".join(parts[:cut])


def _import_edges(node, mod_dot: str, modules: Set[str], files: Set[str]) -> Set[str]:
    """Resolved target modules of one import statement (see build_import_graph)."""
    out: Set[str] = set()
    if isinstance(node, ast.Import):
        for alias in node.names:
            for cand in _import_chain(alias.name):
                hit = _resolve(cand, modules, files)
                if hit:
                    out.add(hit)
                    break
        return out
    if node.level > 0:
        base = _parent_pkg(mod_dot, node.level)
        if node.module:
            module = f"{base}.{node.module}"
            hit = _resolve(module, modules, files)
            if hit:
                out.add(hit)
            for name in node.names:
                alt = _resolve(f"{module}.{name.name}", modules, files)
                if alt:
                    out.add(alt)
        else:
            for name in node.names:
                hit = _resolve(f"{base}.{name.name}", modules, files)
                if hit:
                    out.add(hit)
        return out
    if not node.module:
        return out
    hit = _resolve(node.module, modules, files)
    if hit:
        out.add(hit)
    for name in node.names:
        alt = _resolve(f"{node.module}.{name.name}", modules, files)
        if alt:
            out.add(alt)
    return out


def build_import_graph(root: str) -> Dict[str, Set[str]]:
    """Resolved import edges between the modules that live under root.

    Handles `import a.b.c`, `from a.b import c`, relative imports
    (`from . import x`, `from .sub import y`) and the `and_os.` prefix.
    Names that do not resolve to a file inside root (stdlib, third-party,
    missing) are dropped: the graph is only what this codebase knows.
    """
    files = set(_py_files(root))
    modules = {_module_key(f[:-3]) for f in files if _module_key(f[:-3])}
    graph: Dict[str, Set[str]] = {m: set() for m in modules}

    for rel in sorted(files):
        mod = _module_key(rel[:-3])
        mod_dot = rel[:-3]
        if not mod:
            continue
        try:
            with open(os.path.join(root, rel), "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=rel)
        except (OSError, SyntaxError, ValueError) as err:
            # A file that does not parse is the fs_syntax ring's defect;
            # report nothing here rather than crash the whole probe.
            sys.stderr.write(f"[arch_probe] Notice: skipping {rel} ({type(err).__name__})\n")
            continue
        targets: Set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                targets |= _import_edges(node, mod_dot, modules, files)
        graph[mod] = targets
    return graph


def _import_chain(name: str) -> List[str]:
    """`a.b.c` -> deepest-first candidates [a.b.c, a.b, a]."""
    parts = name.split(".")
    return [".".join(parts[: i + 1]) for i in range(len(parts) - 1, -1, -1)]


def find_long_files(root: str) -> List[Tuple[str, int]]:
    """(root-relative path, line count) for every file over MOST_LINES."""
    flagged: List[Tuple[str, int]] = []
    for rel in _py_files(root):
        try:
            with open(os.path.join(root, rel), "r", encoding="utf-8", errors="replace") as fh:
                lines = sum(1 for _ in fh)
        except OSError as err:
            sys.stderr.write(f"[arch_probe] Notice: unreadable {rel} ({type(err).__name__})\n")
            continue
        if lines > MOST_LINES:
            flagged.append((rel, lines))
    return sorted(flagged)


def find_wide_dirs(root: str) -> List[Tuple[str, int]]:
    """(root-relative dir, .py member count) for dirs over MOST_MEMBERS,
    exempt names/paths per WIDE_DIR_EXEMPT_* applied."""
    counts: Dict[str, int] = {}
    for rel in _py_files(root):
        d = os.path.dirname(rel) or "."
        counts[d] = counts.get(d, 0) + 1
    flagged: List[Tuple[str, int]] = []
    for d in sorted(counts):
        n = counts[d]
        if n <= MOST_MEMBERS:
            continue
        if os.path.basename(d) in WIDE_DIR_EXEMPT_NAMES:
            continue
        if d in WIDE_DIR_EXEMPT_RELPATHS:
            continue
        flagged.append((d, n))
    return flagged


def find_shallow_modules(root: str) -> List[Tuple[str, int, int]]:
    """(dot-module, shown, hidden) for shallow modules under root.

    shown: top-level public functions and public classes (a class counts as
    one interface item, its methods are its hidden surface). hidden: the
    body lines of those definitions - what a user never has to hold in mind
    to call the interface. Shallow: shown > HELD_IN_MIND and hidden <=
    shown * BREAK_EVEN. Method-level lists (the deslop per-type refinement)
    arrive with B2's scope limits documented here on purpose.
    """
    flagged: List[Tuple[str, int, int]] = []
    for rel in _py_files(root):
        mod = _module_key(rel[:-3])
        if not mod or mod in SHALLOW_EXEMPT_MODULES:
            continue
        try:
            with open(os.path.join(root, rel), "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=rel)
        except (OSError, SyntaxError, ValueError) as err:
            sys.stderr.write(f"[arch_probe] Notice: skipping {rel} ({type(err).__name__})\n")
            continue
        shown = 0
        hidden = 0
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if node.name.startswith("_"):
                continue
            shown += 1
            hidden += max(0, node.end_lineno - node.lineno - 1)
        if shown > HELD_IN_MIND and hidden <= shown * BREAK_EVEN:
            flagged.append((mod, shown, hidden))
    return sorted(flagged)


def load_allowlist(path: str) -> List[Dict]:
    """Read the ratchet allowlist; missing file -> empty, corrupt -> ValueError.

    Fail-closed on purpose: a corrupt registry is a defect to be seen, never
    a reason to silently re-expose frozen debt (zero silent exceptions).
    """
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            raise ValueError("'entries' is not a list")
        return entries
    except (OSError, ValueError, json.JSONDecodeError) as err:
        raise ValueError(f"arch allowlist unreadable or corrupt at {path}: {err}") from err


def save_allowlist(path: str, entries: List[Dict]) -> int:
    """Atomically write the allowlist, refusing over the writer-side cap.

    Refusal (not silent truncation, not silent cap growth): a list past
    ALLOWLIST_MAX_ENTRIES means the triage failed and a human must shrink
    the debt or consciously re-decide the cap in code.
    """
    if len(entries) > ALLOWLIST_MAX_ENTRIES:
        raise ValueError(
            f"arch allowlist cap exceeded: {len(entries)} > {ALLOWLIST_MAX_ENTRIES} "
            f"- triage and shrink; do not raise the cap silently"
        )
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"schema_version": 1, "entries": entries}, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    return len(entries)


def is_allowed(lint: str, target: str, entries: List[Dict]) -> bool:
    """A frozen (lint, target) pair matches an allowlist entry exactly."""
    return any(
        e.get("lint") == lint and e.get("target") == target for e in entries
    )


class ArchDepthProbe:
    """Health Grid probe: measures module depth invariants over and_os/.

    Read-only. Findings land in result.errors and count into issues_count;
    whether the ring blocks is the probe policy's decision (B4 wires it in
    as advisory), keeping the probe itself policy-agnostic.
    """

    @staticmethod
    def run(vault_root: str, fix: bool = False, verbose: bool = True) -> BaseProbeResult:
        result = BaseProbeResult(name="Ring 2.6: Architecture Depth Probe", ring=2)
        root = os.path.join(vault_root, "and_os")
        if not os.path.isdir(root):
            return result

        graph = build_import_graph(root)
        cycles = detect_cycles(graph)
        long_files = find_long_files(root)
        wide_dirs = find_wide_dirs(root)
        shallow = find_shallow_modules(root)

        # (lint, target, detail) - the canonical target is what the
        # allowlist ratchet freezes, so a rename-proof finding key.
        findings: List[Tuple[str, str, str]] = []
        for scc in cycles:
            findings.append(("module-cycle", "<->".join(scc),
                             "modules know each other in a circle"))
        for rel, lines in long_files:
            findings.append(("long-file", rel, f"has {lines} lines (> {MOST_LINES})"))
        for d, n in wide_dirs:
            findings.append(("wide-directory", d, f"holds {n} .py members (> {MOST_MEMBERS})"))
        for mod, shown, hidden in shallow:
            findings.append(("shallow-module", mod.replace(".", "/"),
                             f"shows {shown} but hides only {hidden} (break-even >= 1)"))

        allowlist_path = os.path.join(root, ALLOWLIST_DEFAULT_REL)
        try:
            entries = load_allowlist(allowlist_path)
        except ValueError as err:
            result.errors.append(f"allowlist: {err}")
            result.issues_count = len(result.errors)
            result.passed = False
            return result

        suppressed = [f for f in findings if is_allowed(f[0], f[1], entries)]
        suppressed_keys = {(f[0], f[1]) for f in suppressed}
        for lint, target, detail in findings:
            if (lint, target) in suppressed_keys:
                continue
            result.errors.append(f"{lint}: and_os/{target} {detail}")

        result.issues_count = len(result.errors)
        result.passed = result.issues_count == 0
        result.details = {
            "modules": len(graph),
            "cycles": len(cycles),
            "long_files": len(long_files),
            "wide_dirs": len(wide_dirs),
            "shallow_modules": len(shallow),
            "suppressed": len(suppressed),
            "thresholds": {"most_lines": MOST_LINES, "most_members": MOST_MEMBERS,
                           "held_in_mind": HELD_IN_MIND, "break_even": BREAK_EVEN},
        }
        if verbose:
            sys.stderr.write(
                f"[arch_probe] modules={len(graph)} cycles={len(cycles)} "
                f"issues={result.issues_count}\n"
            )
        return result
