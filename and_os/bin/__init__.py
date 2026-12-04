"""Package init for and_os/bin (03.12, wave W-MEMDREAM-0312).

Rule #71 (no bytecode leaks): a package-level guard is the ONLY placement
that protects the submodules' own compilation - a `sys.dont_write_bytecode`
set inside a submodule body executes AFTER that module's pyc has already
been written. and_os/bin had no __init__.py (namespace package), so ANY
interpreter importing and_os.bin.* (observed: the system python 3.15 via
ad-hoc tooling) wrote cpython pyc files into and_os/bin/__pycache__ inside
the Vault (quick_verify Phase 10 gate tripped; observed 03.12 07:19:
dev_flow.cpython-315.pyc, reproduced and trashed per Rule #53). This guard
runs at package init, before any submodule compiles, for every interpreter.
The venv interpreter is pyc-clean by construction (measured 03.12); the
guard covers the remaining interpreters (system python, ad-hoc runs).
"""
import sys

sys.dont_write_bytecode = True
