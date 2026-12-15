#!/usr/bin/env python3
"""port_registry.py — the single port-lookup reader for CONSUMERS
(audit M-X3, 13.14).

BEFORE: port literals were scattered across the probe/display consumers
(sys_cli's AND_Terminal launcher carried 8099 five times, system_dashboard
and system_status probed 8087/8092 inline) — every port move needed an
edit in every consumer, and stale literals predate merges (the kernel
daemon's hardcoded triple missed the tracker the same way, M-K3).

The reader resolves through etc/port_map.json — the canonical local port
registry (C16) that quick_verify phase 9 already keeps in allocation
parity with services.json. Consumers never hold port literals; the
registry holds the allocation truth.

Fail-closed: an unreadable registry or a service without any allocated
port raises PortLookupError — a consumer silently degrading to a stale
literal is exactly the drift class this module removes.
"""

import json
import os

REGISTRY_REL = os.path.join("and_os", "etc", "port_map.json")


class PortLookupError(RuntimeError):
    """The port registry is unreadable or the service has no port."""


def _registry_path() -> str:
    """Portable resolution: the env override first (the house convention,
    same precedence as supervisor_paths), then this file's own tree
    position (lib/health_grid -> vault root)."""
    env = os.getenv("AND_VAULT_ROOT") or os.getenv("AND_ROOT")
    if env:
        return os.path.join(env, REGISTRY_REL)
    here = os.path.dirname(os.path.abspath(__file__))
    vault = os.path.abspath(os.path.join(here, "..", "..", ".."))
    return os.path.join(vault, REGISTRY_REL)


def load_entries() -> list:
    """The raw registry entries (loud on any unreadable shape)."""
    path = _registry_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as err:
        raise PortLookupError(f"port registry unreadable at {path}: {err}")
    entries = data.get("ports")
    if not isinstance(entries, list):
        raise PortLookupError(
            f"port registry malformed at {path}: 'ports' list missing")
    return entries


def ports_for_service(service_id: str) -> list:
    """All ports allocated to a service (sorted, deduplicated).

    A merged multi-contour service (gantt_contours: 8087+8092) owns
    every entry carrying its id.
    """
    ports = sorted({
        e["port"] for e in load_entries()
        if isinstance(e, dict) and e.get("service") == service_id
        and isinstance(e.get("port"), int) and not isinstance(e.get("port"), bool)
    })
    if not ports:
        raise PortLookupError(
            f"service {service_id!r} has no port in the registry")
    return ports


def primary_port(service_id: str) -> int:
    """The service's primary port — the lowest allocation, deterministic
    (for the merged dual-port gantt this is the canonical :8087, matching
    the services.json 'port' field by construction)."""
    return ports_for_service(service_id)[0]