"""
Pipeline Quality Gate & Validation Contracts
AnD os v1.10.0 — Island 2: 3D Pipeline Core (Schema-First Contract Standard)
"""

from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple


@dataclass(frozen=True)
class GateCheckResult:
    """
    Immutable result object produced by an automated Quality Barrier (DoD Gate).
    Acts as the physical cryptographic stamp for entity status promotion.
    """
    gate_id: str                                    # E.g. 'GATE_1_ASSET_INTEGRITY'
    entity_id: str
    passed: bool
    # C-1 (13.12 kernel audit): Optional[bool] — None means "this gate did
    # NOT evaluate this invariant". Pre-fix Gate 2 fabricated literal True
    # for invariants it never checked (synthetic PASS facts in a record
    # that acts as a status-promotion stamp). A consumer must treat None
    # as UNKNOWN, never as a pass.
    scale_is_unitary: Optional[bool] = None          # Scale == (1.0, 1.0, 1.0)
    pivot_is_grounded: Optional[bool] = None         # Z-pivot == 0.0 on base plane
    root_anchor_present: Optional[bool] = None       # Presence of root_master world anchor
    dimensions_actual: Optional[Tuple[float, float, float]] = None
    missing_dependencies: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def summary_code(self) -> str:
        """Compact status code for logging and dashboard telemetry."""
        return "PASS" if self.passed else f"FAIL({len(self.errors)}_ERRORS)"
