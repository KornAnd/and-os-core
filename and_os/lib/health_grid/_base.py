"""health_grid._base — shared probe result container (F5 07.12).

BaseProbeResult lives here (not in the package __init__) so that probe
modules import it from a leaf module: the previous layout made
__init__ import clean_code_probe while clean_code_probe imported
BaseProbeResult back from __init__ - an import cycle that only worked
by initialization order (the class was defined before the trailing
import). arch_probe now keys __init__ as the package (F5) and this
cycle is what it measures; breaking it keeps the graph acyclic.

Public API preserved: `from and_os.lib.health_grid import
BaseProbeResult` still works via the __init__ re-export.
"""

from typing import Dict, Any


class BaseProbeResult:
    def __init__(self, name: str, ring: int = 0):
        self.name = name
        self.ring = ring
        self.passed = True
        self.issues_count = 0
        self.errors = []
        self.warnings = []
        self.details = {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "ring": self.ring,
            "passed": self.passed,
            "issues_count": self.issues_count,
            "errors": self.errors,
            "warnings": self.warnings,
            "details": self.details
        }
