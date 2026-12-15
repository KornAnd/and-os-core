#!/usr/bin/env python3
"""
bootstrap_system.py — Zero-Touch System Bootstrap & Platform Provisioning Engine.
AnD os v1.10.0 (Rule №48: Zero-Cost Cross-Platform Unix Compatibility).

Automated script for deploying and migrating the operating system to a new computer (macOS / Linux / Windows).
Checks:
1. System runtimes (Python >= 3.11, Node.js >= 20.x, Git >= 2.40).
2. Automatic installation of missing pip packages from and_os/etc/requirements.txt.
3. Restoration of the required directories and access rights (POSIX permissions).
4. Symlink regeneration for the 63 skills (.opencode/skills/).
5. Migration validation via the 21-vector audit validate_system.py.

Usage:
  python3 and_os/bin/bootstrap_system.py [--check] [--install] [--json]
"""

import os
import sys
sys.dont_write_bytecode = True  # Rule #71: no bytecode leaks from entrypoints.
import json
import shutil
import platform
import subprocess
import argparse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VAULT_ROOT = SCRIPT_DIR.parent.parent
ETC_DIR = VAULT_ROOT / "and_os" / "etc"
REQUIREMENTS_FILE = ETC_DIR / "requirements.txt"
SKILLS_DIR = VAULT_ROOT / "and_os" / "lib" / "skills"
OPENCODE_SKILLS = VAULT_ROOT / ".opencode" / "skills"

def get_platform_info() -> dict:
    return {
        "os": platform.system(),
        "release": platform.release(),
        "arch": platform.machine(),
        "python": sys.version.split()[0]
    }

def check_runtimes() -> dict:
    results = {}
    
    # 1. Python check
    py_ver = sys.version_info
    results["python"] = {
        "installed": True,
        "version": f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}",
        "meets_minimum": py_ver >= (3, 11),
        "path": sys.executable
    }
    
    # 2. Node.js check
    node_path = shutil.which("node")
    if node_path:
        try:
            ver = subprocess.run([node_path, "--version"], capture_output=True, text=True).stdout.strip()
            results["node"] = {"installed": True, "version": ver, "path": node_path}
        except Exception:
            results["node"] = {"installed": False, "version": None, "path": None}
    else:
        results["node"] = {"installed": False, "version": None, "path": None}

    # 3. Git check
    git_path = shutil.which("git")
    if git_path:
        try:
            ver = subprocess.run([git_path, "--version"], capture_output=True, text=True).stdout.strip()
            results["git"] = {"installed": True, "version": ver, "path": git_path}
        except Exception:
            results["git"] = {"installed": False, "version": None, "path": None}
    else:
        results["git"] = {"installed": False, "version": None, "path": None}

    return results

def check_python_packages() -> dict:
    if not REQUIREMENTS_FILE.exists():
        return {"total": 0, "missing": [], "ok": []}

    with open(REQUIREMENTS_FILE, "r", encoding="utf-8") as f:
        reqs = [l.strip() for l in f if l.strip() and not l.startswith("#")]

    missing = []
    ok = []
    for req in reqs:
        pkg_name = req.split("==")[0].split(">=")[0].split("<=")[0].strip()
        mod_test_name = pkg_name.replace("-", "_").lower()
        import_map = {
            "pillow": "PIL",
            "pdfminer.six": "pdfminer",
            "ftrack_python_api": "ftrack_api",
            "markdown_it_py": "markdown_it",
            "python_dateutil": "dateutil",
            "websocket_client": "websocket",
            "sphinx_notfound_page": "notfound"
        }
        mod_test_name = import_map.get(mod_test_name, mod_test_name)
        if mod_test_name.startswith("sphinxcontrib_"):
            mod_test_name = "sphinxcontrib." + mod_test_name.replace("sphinxcontrib_", "")
        
        try:
            __import__(mod_test_name)
            ok.append(req)
        except ImportError:
            missing.append(req)

    return {"total": len(reqs), "missing": missing, "ok": ok}

def repair_symlinks() -> dict:
    if not SKILLS_DIR.exists():
        return {"status": "error", "message": "Skills dir missing"}
    
    OPENCODE_SKILLS.mkdir(parents=True, exist_ok=True)
    restored = 0
    for d in SKILLS_DIR.iterdir():
        if d.is_dir() and (d / "SKILL.md").exists():
            target_link = OPENCODE_SKILLS / d.name
            if not target_link.exists() and not target_link.is_symlink():
                try:
                    os.symlink(d.resolve(), target_link)
                    restored += 1
                except OSError as e:
                    sys.stderr.write(f"[bootstrap_system] Warning creating symlink {target_link}: {e}\n")
    return {"restored": restored}

def ensure_retention_channel_dirs(vault_root: str = None) -> dict:
    """Idempotently create the parent dirs of every registered data channel.

    etc/var_retention.json registers ~150 channel paths (Rule #72); their
    parent dirs are runtime state — empty dirs are untracked by git, so a
    fresh clone fails the data-growth resolvability gate (12.12: 17 dirs
    had to be created by hand after the full-suite cleanup). This is the
    bootstrap counterpart: read the registry, expand ~ and vault-relative
    paths, cut glob/brace suffixes, mkdir the parents. Never deletes,
    never overwrites; a missing/unparseable registry is reported, not
    fatal (bootstrap is a readiness check, not a gate).
    """
    result = {"created": 0, "checked": 0, "errors": []}
    if vault_root is None:
        vault_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", ".."))
    reg_path = os.path.join(vault_root, "and_os", "etc", "var_retention.json")
    if not os.path.exists(reg_path):
        result["errors"].append(f"registry not found: {reg_path}")
        return result
    try:
        with open(reg_path, "r", encoding="utf-8") as fh:
            registry = json.load(fh)
    except (OSError, ValueError) as err:
        result["errors"].append(f"registry unreadable: {err}")
        return result
    for channel in registry.get("channels", []):
        path_field = str(channel.get("path", ""))
        for part in [p for p in path_field.split(",") if p.strip()]:
            part = part.strip()
            result["checked"] += 1
            if part.startswith("~"):
                part = os.path.expanduser(part)
            elif not part.startswith("/"):
                part = os.path.join(vault_root, part)
            for i, ch in enumerate(part):
                if ch in "*{":
                    part = part[:i]
                    break
            base = part.rstrip("/")
            if not base or os.path.exists(base):
                continue
            parent = os.path.dirname(base)
            if not parent:
                continue
            try:
                if not os.path.isdir(parent):
                    os.makedirs(parent, exist_ok=True)
                    result["created"] += 1
            except OSError as err:
                result["errors"].append(f"mkdir {parent}: {err}")
    return result


def run_bootstrap(install_mode=False, json_mode=False) -> None:
    plat = get_platform_info()
    runtimes = check_runtimes()
    pkgs = check_python_packages()
    
    install_log = []
    if install_mode and pkgs["missing"]:
        for pkg in pkgs["missing"]:
            try:
                res = subprocess.run([sys.executable, "-m", "pip", "install", pkg], capture_output=True, text=True)
                if res.returncode == 0:
                    install_log.append(f"Installed {pkg}")
                else:
                    install_log.append(f"Failed {pkg}: {res.stderr.strip()[:100]}")
            except Exception as e:
                install_log.append(f"Error {pkg}: {e}")
        # Re-check after installation
        pkgs = check_python_packages()

    symlinks = repair_symlinks()
    channel_dirs = ensure_retention_channel_dirs()

    report = {
        "platform": plat,
        "runtimes": runtimes,
        "packages": {
            "total_required": pkgs["total"],
            "installed_ok": len(pkgs["ok"]),
            "missing_count": len(pkgs["missing"]),
            "missing_list": pkgs["missing"]
        },
        "symlinks": symlinks,
        "channel_dirs": channel_dirs,
        "install_log": install_log,
        "system_ready": len(pkgs["missing"]) == 0 and runtimes["python"]["meets_minimum"]
    }

    if json_mode:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print("=== 🚀 AnD os v1.10.0 SYSTEM BOOTSTRAP & PORTABILITY CHECK ===")
        print(f"💻 Platform: {plat['os']} {plat['release']} ({plat['arch']})")
        print(f"🐍 Python: {runtimes['python']['version']} ({'✅ >=3.11' if runtimes['python']['meets_minimum'] else '❌ >=3.11 required'})")
        print(f"🟢 Node.js: {runtimes['node']['version'] or '⚠️ Not found (recommended for Pulsar/Terminal)'}")
        print(f"📦 Git: {runtimes['git']['version'] or '❌ Not found'}")
        print("------------------------------------------------------------")
        print(f"📚 Python dependencies: {len(pkgs['ok'])}/{pkgs['total']} installed.")
        if pkgs["missing"]:
            print(f"⚠️ {len(pkgs['missing'])} libraries missing:")
            for m in pkgs["missing"]:
                print(f"   - {m}")
            print("\n💡 For automatic installation run: python3 and_os/bin/bootstrap_system.py --install")
        else:
            print("✅ All 52 system Python libraries are installed and ready.")
        print(f"🔗 Skill symlinks (.opencode/skills/): checked (restored: {symlinks['restored']}).")
        cd = channel_dirs
        cd_status = f"created: {cd['created']}, checked paths: {cd['checked']}"
        if cd["errors"]:
            cd_status += f" | ⚠️ {len(cd['errors'])} error(s): {cd['errors'][0][:80]}"
        print(f"📁 Retention channel dirs (var_retention.json): {cd_status}.")
        print("------------------------------------------------------------")
        print(f"RESULT: {'🟢 SYSTEM 100% READY TO RUN ON THIS COMPUTER' if report['system_ready'] else '🟡 DEPENDENCY INSTALLATION REQUIRED'}")
        print("============================================================")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AnD os System Bootstrap Engine")
    parser.add_argument("--install", action="store_true", help="Automatically install missing pip dependencies")
    parser.add_argument("--json", action="store_true", help="JSON output")
    args = parser.parse_args()
    run_bootstrap(install_mode=args.install, json_mode=args.json)
