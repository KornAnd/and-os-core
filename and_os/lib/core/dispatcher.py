"""
dispatcher.py — Core In-Process Operation Registry & Secure Dispatcher
AnD os v1.10.0 — Core Architecture Layer (Unix-Grade Microkernel Dispatch)

Defines:
  - OperationHandler: Callable interface (OperationRequest -> OperationResult)
  - CoreRegistry: Thread-safe in-process catalog of OperationSpec & Handlers
  - CoreDispatcher: Validates requests against specs, checks capabilities,
    times execution, guarantees postcondition evidence, captures events,
    and returns deterministic OperationResult records.
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from typing import Any, Callable, Dict, Optional, Tuple

from and_os.lib.core.operation_contract import (
    Capability,
    OperationError,
    OperationRequest,
    OperationResult,
    OperationSpec,
    SchemaValidationError,
)
from and_os.lib.core.bus import emit_event

OperationHandler = Callable[[OperationRequest], OperationResult]


def _journal_dispatch(request, op_id, success, elapsed, error_code=None,
                      emit_audit_event=True):
    """K-H5 (13.12 kernel audit): journal EVERY dispatch outcome — success
    and all failure classes. The pre-fix audit event fired ONLY on the
    handler-executed path (step 6), so OPERATION_NOT_FOUND, HANDLER_NOT_FOUND,
    PERMISSION_DENIED, INVALID_PARAMS, HANDLER_EXCEPTION and
    INVALID_RESULT_SCHEMA all returned with NO trace — capability-probe
    attempts and handler crashes are exactly what post-incident forensics
    (get_recent_events) needs. Best-effort: a journal failure never breaks
    the dispatch (stderr warn, same posture as the success path)."""
    if not emit_audit_event:
        return
    payload = {
        "operation_id": op_id,
        "caller": request.caller,
        "success": success,
        "elapsed_seconds": round(elapsed, 4),
    }
    if error_code:
        payload["error_code"] = error_code
    try:
        emit_event(
            event_type="OPERATION_DISPATCHED",
            payload=payload,
            source="dispatcher",
            provenance={"idempotency_key": request.idempotency_key},
        )
    except (OSError, RuntimeError) as err:
        sys.stderr.write(f"[dispatcher] Warning emitting dispatch event: {err}\n")


class RegistryError(RuntimeError):
    """Raised when an operation cannot be registered or resolved."""
    pass


class CoreRegistry:
    """
    In-process singleton registry of all verified operations in AnD os.
    Provides strict versioned resolution and capability introspection.
    THREAD-SAFETY (M-dispatch-4, 13.12 kernel audit): all mutations and
    lookups are guarded by an RLock — pre-fix the module docstring's
    "Thread-safe" claim was an over-claim (no locks; register's
    check-then-act raced under concurrent registration).
    """

    def __init__(self):
        self._specs: Dict[Tuple[str, str], OperationSpec] = {}
        self._handlers: Dict[Tuple[str, str], OperationHandler] = {}
        self._lock = threading.RLock()

    def register(self, spec: OperationSpec, handler: OperationHandler) -> None:
        """Registers an operation specification and its deterministic handler."""
        key = (spec.operation_id, spec.version)
        with self._lock:
            if key in self._specs:
                raise RegistryError(
                    f"Operation '{spec.operation_id}' v'{spec.version}' is already registered."
                )
            self._specs[key] = spec
            self._handlers[key] = handler

    def get_spec(self, operation_id: str, version: str) -> Optional[OperationSpec]:
        """Retrieves an operation specification by ID and version."""
        with self._lock:
            return self._specs.get((operation_id, version))

    def get_handler(self, operation_id: str, version: str) -> Optional[OperationHandler]:
        """Retrieves an operation handler by ID and version."""
        with self._lock:
            return self._handlers.get((operation_id, version))

    def list_operations(self) -> Dict[str, str]:
        """Lists all registered operation IDs and their versions."""
        with self._lock:
            return {f"{k[0]}@{k[1]}": spec.description for k, spec in self._specs.items()}


# Global microkernel registry instance
CORE_REGISTRY = CoreRegistry()


class CoreDispatcher:
    """
    Central execution dispatcher.
    Enforces contract validation, capabilities, and the event journal.
    TIMEOUT HONESTY (13.12 kernel audit): the dispatcher does NOT enforce
    OperationSpec.default_timeout in-process — the only enforced timeout
    is the handler-level hang-guard on the system.audit subprocess
    (K-H4). default_timeout remains declared contract metadata.
    """

    def __init__(self, registry: CoreRegistry = CORE_REGISTRY):
        self.registry = registry

    def dispatch(
        self,
        request: OperationRequest,
        caller_capabilities: Optional[Tuple[Capability, ...]] = None,
        emit_audit_event: bool = True
    ) -> OperationResult:
        """
        Dispatches an OperationRequest through the microkernel pipeline:
          1. Operation & version resolution in registry (Fail closed if unknown).
          2. Capability permission verification.
          3. Input parameter schema validation.
          4. Execution with deterministic timing.
          5. Result schema & Anti-Beta-Tester postcondition evidence check.
          6. Event journal logging.
        """
        start_time = time.monotonic()
        op_id = request.operation_id
        ver = request.version

        # 1. Resolve operation specification
        spec = self.registry.get_spec(op_id, ver)
        if spec is None:
            elapsed = time.monotonic() - start_time
            err = OperationError(
                code="OPERATION_NOT_FOUND",
                message=f"Operation '{op_id}' version '{ver}' is not registered in the core registry.",
                details={"operation_id": op_id, "version": ver},
                recoverable=False,
            )
            _journal_dispatch(request, op_id, False, elapsed, error_code=err.code, emit_audit_event=emit_audit_event)
            return OperationResult(
                operation_id=op_id,
                success=False,
                error=err,
                elapsed_seconds=round(elapsed, 4),
            )

        handler = self.registry.get_handler(op_id, ver)
        if handler is None:
            elapsed = time.monotonic() - start_time
            err = OperationError(
                code="HANDLER_NOT_FOUND",
                message=f"Specification exists for '{op_id}' v'{ver}', but no handler is bound.",
                recoverable=False,
            )
            _journal_dispatch(request, op_id, False, elapsed, error_code=err.code, emit_audit_event=emit_audit_event)
            return OperationResult(
                operation_id=op_id,
                success=False,
                error=err,
                elapsed_seconds=round(elapsed, 4),
            )

        # 2. Check capabilities
        # C14 K7: fail closed — an omitted capability grant is treated as an
        # empty set (no access), never as full access. Callers must declare
        # the capabilities they hold explicitly.
        if spec.capabilities_required:
            caller_caps_set = set(caller_capabilities) if caller_capabilities is not None else set()
            missing = [cap for cap in spec.capabilities_required if cap not in caller_caps_set]
            if missing:
                elapsed = time.monotonic() - start_time
                err = OperationError(
                    code="PERMISSION_DENIED",
                    message=f"Caller '{request.caller}' lacks required capabilities: {[c.value for c in missing]}",
                    details={"missing_capabilities": [c.value for c in missing]},
                    recoverable=False,
                )
                _journal_dispatch(request, op_id, False, elapsed, error_code=err.code, emit_audit_event=emit_audit_event)
                return OperationResult(
                    operation_id=op_id,
                    success=False,
                    error=err,
                    elapsed_seconds=round(elapsed, 4),
                )

        # 3. Validate input parameters schema
        try:
            spec.validate_request(request)
        except SchemaValidationError as e:
            elapsed = time.monotonic() - start_time
            err = OperationError(
                code="INVALID_PARAMS",
                message=f"Parameter schema validation failed: {e}",
                details={"error": str(e)},
                recoverable=False,
            )
            _journal_dispatch(request, op_id, False, elapsed, error_code=err.code, emit_audit_event=emit_audit_event)
            return OperationResult(
                operation_id=op_id,
                success=False,
                error=err,
                elapsed_seconds=round(elapsed, 4),
            )

        # 4. Execute handler
        try:
            raw_result = handler(request)
        except Exception as exc:
            elapsed = time.monotonic() - start_time
            err = OperationError(
                code="HANDLER_EXCEPTION",
                message=f"Unhandled exception in operation handler: {exc}",
                details={"traceback": traceback.format_exc()},
                recoverable=False,
            )
            _journal_dispatch(request, op_id, False, elapsed, error_code=err.code, emit_audit_event=emit_audit_event)
            return OperationResult(
                operation_id=op_id,
                success=False,
                error=err,
                elapsed_seconds=round(elapsed, 4),
            )

        elapsed = time.monotonic() - start_time

        # K-H6 (13.12 kernel audit): the handler return was UNVALIDATED — a
        # non-OperationResult return (dict/None/tuple) hit `raw_result.success`
        # BELOW, OUTSIDE the try (which guards only the CALL), raising a raw
        # AttributeError that escaped the dispatcher's "never raises, returns a
        # deterministic OperationResult" contract. Validate the type; fail closed.
        if not isinstance(raw_result, OperationResult):
            err = OperationError(
                code="INVALID_RESULT_TYPE",
                message=(f"Handler for '{op_id}' v'{ver}' returned "
                         f"{type(raw_result).__name__}, not OperationResult"),
                recoverable=False,
            )
            _journal_dispatch(request, op_id, False, elapsed,
                              error_code=err.code,
                              emit_audit_event=emit_audit_event)
            return OperationResult(
                operation_id=op_id,
                success=False,
                error=err,
                elapsed_seconds=round(elapsed, 4),
            )

        # 5. Validate output payload schema if successful
        if raw_result.success:
            try:
                spec.validate_result_data(raw_result.data)
            except SchemaValidationError as sve:
                err = OperationError(
                    code="INVALID_RESULT_SCHEMA",
                    message=f"Handler returned invalid result data schema: {sve}",
                    details={"error": str(sve)},
                    recoverable=False,
                )
                _journal_dispatch(request, op_id, False, elapsed, error_code=err.code, emit_audit_event=emit_audit_event)
                return OperationResult(
                    operation_id=op_id,
                    success=False,
                    error=err,
                    elapsed_seconds=round(elapsed, 4),
                )

        # Construct final timed result (preserving postcondition evidence)
        final_result = OperationResult(
            operation_id=raw_result.operation_id,
            success=raw_result.success,
            data=raw_result.data,
            error=raw_result.error,
            postcondition_evidence=raw_result.postcondition_evidence,
            elapsed_seconds=round(elapsed, 4),
        )

        # 6. Event journal logging (K-H5: unified helper — EVERY outcome
        # journals now; the pre-fix inline emit only covered this path).
        _journal_dispatch(request, op_id, final_result.success,
                          final_result.elapsed_seconds,
                          emit_audit_event=emit_audit_event)

        return final_result
