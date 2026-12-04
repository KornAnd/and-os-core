"""
skill_probe.py — Ring 3.5: Multi-core Parallel Skill Operating Stack (SOS) Probe.
Covers:
  - Skill ABI contract (required fields, island 1..9, modality, semver,
    lifecycle set, 'Use when' trigger) - 26.11 skill audit F-S4
  - Symlinks in .opencode/skills/
  - Internal skill script compilation
  - Optional canary test execution (probe_cmd)
  - Canary contract warning: EXECUTABLE_ENGINE with local scripts must
    ship scripts/canary.py (facade-bound skills are exempt)
"""

import json
import os
import re
import sys
import time
import tokenize
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, List
from and_os.lib.health_grid import BaseProbeResult

IGNORE_DIRS = {".space", ".obsidian", ".trash", "Trash", ".opencode", ".makemd", ".smart-env", ".git", "node_modules", ".archive", "scripts", "references"}

# ABI contract constants (26.11 skill audit F-S4). SSoT:
# island range -> and_os/etc/ISLANDS_ROUTER.md (9 islands);
# modalities / lifecycle -> and_os/etc/SKILL_MODULE_ABI.md.
ABI_ISLAND_MIN, ABI_ISLAND_MAX = 1, 9
ABI_MODALITIES = ("EXECUTABLE_ENGINE", "DECLARATIVE_KNOWLEDGE",
                  "PROCEDURAL_AUTOMATION")
ABI_LIFECYCLES = ("ACTIVE", "EXPERIMENTAL", "REVIEW", "DEPRECATED", "ARCHIVED")
ABI_REQUIRED_FIELDS = ("name", "description", "version", "lifecycle",
                       "island", "modality")


def parse_frontmatter(content: str) -> Dict[str, Any]:
    res = {}
    if not content.startswith("---"):
        return res
    parts = content.split("---", 2)
    if len(parts) < 3:
        return res
    for line in parts[1].splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            res[key.strip()] = val.strip().strip('"').strip("'")
    return res


def _check_abi_contract(fm: Dict[str, Any], skill_path: str,
                        result: Dict[str, Any]) -> None:
    """ABI contract validation (26.11 skill audit F-S4).

    Hard checks fail the skill (defect): required frontmatter, island
    1..9, modality set, strict semver, lifecycle set, 'Use when' trigger.
    The canary contract is a warning (never a defect): facade-bound
    EXECUTABLE_ENGINE skills have no local scripts/, and their probe_cmd
    against the bound engine is the smoke canary.
    """
    for field in ABI_REQUIRED_FIELDS:
        if not fm.get(field):
            result["valid"] = False
            result["errors"].append(
                f"ABI contract: missing frontmatter field '{field}'")
    island = str(fm.get("island", "")).strip()
    if island:
        try:
            isl = int(island)
        except ValueError:
            result["valid"] = False
            result["errors"].append(
                f"ABI contract: island is not an integer: {island!r}")
        else:
            if not ABI_ISLAND_MIN <= isl <= ABI_ISLAND_MAX:
                result["valid"] = False
                result["errors"].append(
                    f"ABI contract: island {isl} outside "
                    f"{ABI_ISLAND_MIN}..{ABI_ISLAND_MAX} "
                    f"(SSoT: ISLANDS_ROUTER.md)")
    modality = str(fm.get("modality", "")).strip()
    if modality and modality not in ABI_MODALITIES:
        result["valid"] = False
        result["errors"].append(
            f"ABI contract: unknown modality {modality!r} "
            f"(allowed: {', '.join(ABI_MODALITIES)})")
    version = str(fm.get("version", "")).strip()
    if version and not re.match(r"^\d+\.\d+\.\d+$", version):
        result["valid"] = False
        result["errors"].append(
            f"ABI contract: version {version!r} is not strict semver X.Y.Z")
    lifecycle = str(fm.get("lifecycle", "")).strip()
    if lifecycle and lifecycle not in ABI_LIFECYCLES:
        result["valid"] = False
        result["errors"].append(
            f"ABI contract: unknown lifecycle {lifecycle!r} "
            f"(allowed: {', '.join(ABI_LIFECYCLES)})")
    description = str(fm.get("description", "")).strip()
    if description and not description.lower().startswith("use when"):
        result["valid"] = False
        result["errors"].append(
            "ABI contract: description must start with 'Use when' "
            "(trigger contract)")
    if modality == "EXECUTABLE_ENGINE":
        scripts_dir = os.path.join(skill_path, "scripts")
        local_scripts = []
        if os.path.isdir(scripts_dir):
            local_scripts = [f for f in os.listdir(scripts_dir)
                             if f.endswith(".py")]
        if local_scripts and "canary.py" not in local_scripts:
            result["warnings"].append(
                "ABI contract: EXECUTABLE_ENGINE with local scripts lacks "
                "scripts/canary.py (<500ms smoke)")


class SkillProbe:
    @staticmethod
    def audit_single_skill(vault_root: str, skill_name: str, skill_path: str, run_probes: bool = False,
                          bindings: Dict[str, Any] = None) -> Dict[str, Any]:
        result = {
            "name": skill_name,
            "valid": True,
            "errors": [],
            "warnings": [],
            "version": "unknown",
            "lifecycle": "unknown",
            "probe_result": None
        }

        skill_md = os.path.join(skill_path, "SKILL.md")
        if not os.path.exists(skill_md):
            result["valid"] = False
            result["errors"].append("SKILL.md missing")
            return result

        # 1. Frontmatter
        try:
            with open(skill_md, "r", encoding="utf-8") as f:
                content = f.read()
            fm = parse_frontmatter(content)
            if fm:
                result["version"] = str(fm.get("version", "1.0.0"))
                result["lifecycle"] = str(fm.get("lifecycle", "ACTIVE"))
                _check_abi_contract(fm, skill_path, result)
                probe_cmd = fm.get("probe_cmd")
                if run_probes and probe_cmd:
                    # Rule #68 (golden interpreter): probe commands that use a bare
                    # `python3` must resolve to the canonical venv, never to a PATH
                    # shadow (audit R2: bare-`python3` probes compiled non-golden
                    # cpython pyc into lib/core/__pycache__).
                    probe_env = os.environ.copy()
                    venv_bin = os.path.join(vault_root, "and_os", ".venv", "bin")
                    if os.path.isdir(venv_bin):
                        probe_env["PATH"] = venv_bin + os.pathsep + probe_env.get("PATH", "")
                    # C13 F4 (defense in depth for Rule #68 / Rule #50): even
                    # if a probe command pins a non-golden interpreter, it
                    # must not compile bytecode into the immutable kernel.
                    # The PATH shadow alone cannot stop an absolute python3.
                    probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
                    # S3 shell=True — documented rationale (03.12 W-FIX3
                    # F-SEC-2): probe_cmd is the declared probe command of
                    # the skill's SKILL.md frontmatter (owner/agent-managed
                    # Vault content, the skill ABI), not remote input; the
                    # 3s timeout + venv PATH shadow + bytecode guard bound
                    # the blast radius.
                    p_res = subprocess.run(probe_cmd, shell=True, cwd=vault_root, env=probe_env, capture_output=True, text=True, timeout=3.0)
                    result["probe_result"] = {"cmd": probe_cmd, "success": p_res.returncode == 0}
                    if p_res.returncode != 0:
                        result["warnings"].append(f"Canary probe failed: {probe_cmd}")
        except Exception as e:
            result["valid"] = False
            result["errors"].append(f"Read error: {e}")

        # 2. Symlink
        opencode_skills = os.path.join(vault_root, ".opencode", "skills")
        symlink_path = os.path.join(opencode_skills, skill_name)
        if not os.path.exists(symlink_path) and not os.path.islink(symlink_path):
            result["warnings"].append(f"Symlink missing: .opencode/skills/{skill_name}")

        # 3.5. SKILL_BINDINGS.json modality value-check
        # (04.12 W-SKILLS-FIX-0412 X5): sos_auditor.py checks membership
        # only; the agent-browser incident (frontmatter
        # PROCEDURAL_AUTOMATION vs bindings DECLARATIVE_KNOWLEDGE) was
        # invisible to the probe. Contract violation -> hard error.
        if bindings and skill_name in bindings and fm:
            bmod = str(bindings[skill_name].get("modality") or "").strip()
            fmod = str(fm.get("modality") or "").strip()
            if bmod and fmod and bmod != fmod:
                result["valid"] = False
                result["errors"].append(
                    f"SKILL_BINDINGS modality drift: bindings={bmod} "
                    f"frontmatter={fmod}")

        # 3. Python compilation
        for root, _, files in os.walk(skill_path):
            for file in files:
                if file.endswith(".py"):
                    try:
                        script_path = os.path.join(root, file)
                        with tokenize.open(script_path) as source_file:
                            compile(source_file.read(), script_path, "exec")
                    except (SyntaxError, UnicodeError, OSError) as error:
                        result["valid"] = False
                        result["errors"].append(f"Python error in {file}: {error}")

        if result["errors"]:
            result["valid"] = False
        return result

    @classmethod
    def run(cls, vault_root: str, run_probes: bool = False, max_workers: int = 8, fix: bool = False, verbose: bool = True) -> BaseProbeResult:
        res = BaseProbeResult(name="Ring 3.5: Skill Operating Stack (SOS) Probe", ring=3)
        skills_dir = os.path.join(vault_root, "and_os", "lib", "skills")

        if not os.path.exists(skills_dir):
            res.passed = False
            res.issues_count = 1
            res.errors.append("and_os/lib/skills/ missing")
            return res

        skill_dirs = [
            (d, os.path.join(skills_dir, d))
            for d in os.listdir(skills_dir)
            if os.path.isdir(os.path.join(skills_dir, d)) and d not in IGNORE_DIRS
        ]

        # SKILL_BINDINGS.json map (X5 value-check input); missing/corrupt
        # file degrades to no value-check (membership-only, as before).
        bindings: Dict[str, Any] = {}
        bindings_path = os.path.join(vault_root, "and_os", "etc", "SKILL_BINDINGS.json")
        try:
            with open(bindings_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                bindings = loaded
        except (OSError, ValueError):
            bindings = {}

        results = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(cls.audit_single_skill, vault_root, s_name, s_path, run_probes, bindings): s_name
                for s_name, s_path in skill_dirs
            }
            for future in as_completed(future_map):
                results.append(future.result())

        invalid_skills = [r for r in results if not r["valid"]]
        warn_skills = [r for r in results if r["warnings"]]

        res.issues_count = len(invalid_skills)
        res.passed = (len(invalid_skills) == 0)
        res.details = {
            "total_skills": len(results),
            "valid_skills": len(results) - len(invalid_skills),
            "invalid_skills": len(invalid_skills),
            "warnings_skills": len(warn_skills)
        }

        for inv in invalid_skills:
            res.errors.append(f"Skill {inv['name']}: {', '.join(inv['errors'])}")

        return res
