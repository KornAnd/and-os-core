"""read_only.py — process-level read-only guard for the Health Grid (audit C-07, 23.11).

The full Health Grid contains probe writers (DoD sec_audit state, the LinkProbe
fingerprint cache, the --save-report snapshot). A read-only audit must not
update cache/history/baseline. The flag is process-scoped: validate_system sets
it for the duration of a --read-only run, and every probe thread in that
process (ThreadPoolExecutor shares the interpreter) consults it before a
mutation. Writers that see the flag skip their write; the mutation canary stays
a BLOCKING backstop in read-only mode (any vault mutation = hard failure), so
"read-only" is verified at the process level, not merely declared.
"""

_READ_ONLY = False


def set_read_only(flag) -> None:
    """Sets the process-scoped read-only flag for the current audit run."""
    global _READ_ONLY
    _READ_ONLY = bool(flag)


def is_read_only() -> bool:
    """True while a read-only audit run is in progress in this process."""
    return _READ_ONLY
