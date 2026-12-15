"""
Quality Gatekeeper & Enforcement Engine
AnD os v1.10.0 — Island 2: 3D Pipeline Core (Production Skeleton)
"""

from typing import Dict, Any, List, Optional, Tuple
import math

from and_os.lib.core.cg.schema import AssetSpec, ShotSpec, EntityStatus, GateCheckResult
from .base import PipelineIntegrityError


class GateKeeper:
    """
    Enforces quality boundaries between production phases.
    Operates on pure metrics and metadata, keeping DCC implementations isolated.
    """

    EPSILON = 1e-4

    @classmethod
    def evaluate_asset_gate_1(cls, metrics: Dict[str, Any], spec: AssetSpec) -> GateCheckResult:
        """
        GATE 1: Asset Definition of Done (DoD) Verification.
        Invariants:
          1. Unitary Scale: scale == (1.0, 1.0, 1.0)
          2. Grounded Origin: pivot_z == 0.0 (object sits exactly on ground plane)
          3. Root Anchor: must possess root_master world anchor
          4. Valid Collection: named col_asset_<asset_id>
             — ADVISORY (C-L1, 13.12 system audit): a missing or deviant
               collection name yields a WARNING, NOT a gate failure. `passed`
               reflects invariants 1-3 only; a consumer promoting an asset on
               `passed` promotes an asset whose collection naming is UNVERIFIED
               (not necessarily valid). Invariant 4 is naming guidance, not a
               hard DoD gate.
        """
        errors: List[str] = []
        warnings: List[str] = []

        # 1. Scale Invariant
        scale = metrics.get("scale", (0.0, 0.0, 0.0))
        scale_ok = all(abs(s - 1.0) < cls.EPSILON for s in scale)
        if not scale_ok:
            errors.append(f"Scale non-unitary: {scale}. Must be (1.0, 1.0, 1.0)")

        # 2. Pivot Invariant (base plane Z=0)
        pivot_z = metrics.get("pivot_z", 1.0)
        pivot_ok = abs(pivot_z) < cls.EPSILON
        if not pivot_ok:
            errors.append(f"Origin pivot Z={pivot_z:.4f} is not on base plane Z=0.0")

        # 3. Root Kinematic Anchor
        has_root = bool(metrics.get("has_root_anchor", False))
        if not has_root:
            errors.append("Missing mandatory 'root_master' bone/locator anchor")

        # 4. Collection Naming
        expected_col = f"col_asset_{spec.id}"
        actual_col = metrics.get("root_collection_name", "")
        if actual_col and actual_col != expected_col:
            warnings.append(f"Root collection '{actual_col}' deviates from standard '{expected_col}'")
        elif not actual_col:
            # C-2 (13.12 kernel audit): a MISSING collection name used to
            # SILENTLY SKIP the invariant (`if actual_col and ...`) — the
            # exact case the check exists to catch (no collection = no
            # evidence the asset follows the standard). Missing data is
            # reported as UNVERIFIED, never a silent pass.
            warnings.append(
                f"Root collection name MISSING from metrics — invariant "
                f"'{expected_col}' UNVERIFIED (missing data, not a pass)"
            )

        # 5. Bounding box deviation check (warn if > 25% difference)
        actual_bbox = metrics.get("bounding_box")
        if actual_bbox and spec.bounding_box_target:
            for axis_name, act_dim, exp_dim in zip(["X", "Y", "Z"], actual_bbox, spec.bounding_box_target):
                if exp_dim > 0:
                    deviation = abs(act_dim - exp_dim) / exp_dim
                    if deviation > 0.25:
                        warnings.append(
                            f"Dimension along {axis_name} deviates by {deviation*100:.1f}% "
                            f"(expected {exp_dim}m, actual {act_dim:.2f}m)"
                        )

        passed = len(errors) == 0

        return GateCheckResult(
            gate_id="GATE_1_ASSET_INTEGRITY",
            entity_id=spec.id,
            passed=passed,
            scale_is_unitary=scale_ok,
            pivot_is_grounded=pivot_ok,
            root_anchor_present=has_root,
            dimensions_actual=actual_bbox,
            errors=errors,
            warnings=warnings
        )

    @classmethod
    def evaluate_shot_gate_2(
        cls,
        shot_spec: ShotSpec,
        asset_registry: Dict[str, AssetSpec]
    ) -> GateCheckResult:
        """
        GATE 2: Shot Assembly Pre-Flight Check.
        Invariants:
          1. Dependency Integrity: All referenced assets must exist and be in FROZEN state.
          2. Version Pinning (C-4, 13.12 kernel audit — was DEAD): a
             referenced asset must be at least the shot's pinned
             target_version (the environment asset carries no pin).
          3. Timeline Bounds: frame_end >= frame_start.
        """
        errors: List[str] = []
        missing: List[str] = []
        unfrozen: List[str] = []

        # 1. Timeline check
        if shot_spec.frame_end < shot_spec.frame_start:
            errors.append(f"Invalid frame range: [{shot_spec.frame_start} .. {shot_spec.frame_end}]")

        # 2. Dependency audit (asset_id + its pinned version, if any)
        pinned_refs: List[Tuple[str, Optional[int]]] = [
            (ref.asset_id, ref.target_version) for ref in shot_spec.required_assets
        ]
        if shot_spec.environment_asset_id:
            pinned_refs.append((shot_spec.environment_asset_id, None))

        for a_id, pinned_version in pinned_refs:
            if a_id not in asset_registry:
                missing.append(a_id)
                errors.append(f"Referenced asset '{a_id}' does not exist in asset registry")
            else:
                asset = asset_registry[a_id]
                if asset.status != EntityStatus.FROZEN:
                    unfrozen.append(a_id)
                    errors.append(f"Asset '{a_id}' is in '{asset.status.value}' state, must be 'FROZEN'")
                # C-4 (13.12 kernel audit): target_version was declared but
                # NEVER enforced — version pinning was dead. A FROZEN asset
                # older than the shot's pin must fail the gate loudly.
                if pinned_version is not None:
                    # C-L2 (13.12 system audit): a pin < 1 is INVALID —
                    # `asset.version < pinned_version` would ALWAYS pass for
                    # pinned_version <= 0 (asset versions start at 1),
                    # silently disabling the pin. Reject it loudly.
                    if pinned_version < 1:
                        errors.append(
                            f"Asset '{a_id}' reference pins an invalid "
                            f"target_version={pinned_version} (pins must be "
                            f">= 1)"
                        )
                    elif asset.version < pinned_version:
                        errors.append(
                            f"Asset '{a_id}' is v{asset.version}, but the shot "
                            f"pins target_version={pinned_version} — stale asset "
                            f"against pinned reference"
                        )

        passed = len(errors) == 0

        return GateCheckResult(
            gate_id="GATE_2_SHOT_INTEGRITY",
            entity_id=shot_spec.id,
            passed=passed,
            # C-1 (13.12 kernel audit): Gate 2 evaluates dependency integrity
            # and timeline bounds ONLY — it never measures scale, pivot or
            # root anchors. Pre-fix it fabricated literal True for all three
            # (synthetic facts in a status-promotion stamp). None = not
            # evaluated (UNKNOWN); Gate 1 is the only evaluator of these.
            scale_is_unitary=None,
            pivot_is_grounded=None,
            root_anchor_present=None,
            missing_dependencies=missing + unfrozen,
            errors=errors
        )
