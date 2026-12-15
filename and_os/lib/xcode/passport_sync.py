"""
passport_sync.py — Island 9 Passport Synchronizer (Brain & Muscle Parity).
Synchronizes physical /WORK/xcode/ projects with Nero/xcode/ Markdown passports
and updates Проекты_Xcode.base metadata.
"""

import os
import sys
from pathlib import Path
from typing import Dict, Any, List
from and_os.lib.xcode.inspector import XcodeInspector


def _atomic_write_text(path, content: str) -> None:
    """C-01 atomic write (E-F16, audit 13.14): temp + fsync + replace —
    a timeout-kill mid-write used to leave a truncated passport note."""
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError as err:
                print(f"[passport_sync] warning: orphan temp not removed "
                      f"({tmp}): {err}", file=sys.stderr)


class XcodePassportSync:
    # F-M (13.12 system audit): hardcoded ~ -> env override +
    # home-relative canonical (same AND_VAULT_ROOT/AND_ROOT contract as
    # root_config; no username).
    DEFAULT_VAULT = Path(os.getenv("AND_VAULT_ROOT") or os.getenv("AND_ROOT")
                         or Path.home() / "Documents" / "Obsidian Vault")

    def __init__(self, vault_root: Path = None, inspector: XcodeInspector = None):
        self.vault_root = vault_root or self.DEFAULT_VAULT
        self.xcode_dir = self.vault_root / "Nero" / "xcode" / "projects"
        self.inspector = inspector or XcodeInspector()

    def sync(self) -> Dict[str, Any]:
        """Synchronizes all detected Xcode projects into Nero/xcode/projects/ passports."""
        projects = self.inspector.scan_projects()
        self.xcode_dir.mkdir(parents=True, exist_ok=True)

        synced = []
        created = []
        updated = []

        for proj in projects:
            proj_id = proj["id"]
            passport_path = self.xcode_dir / f"{proj_id}.md"

            content = self._render_passport(proj)
            if not passport_path.exists():
                _atomic_write_text(passport_path, content)
                created.append(proj_id)
            else:
                # E-F16 (audit 13.14): diff-skip — the daily full
                # rewrite churned mtime/content even when nothing
                # changed (and a timeout-kill mid-write truncated the
                # note; the write itself is atomic now).
                try:
                    current = passport_path.read_text(encoding="utf-8")
                except OSError:
                    current = None
                if current != content:
                    _atomic_write_text(passport_path, content)
                    updated.append(proj_id)

            synced.append(proj_id)

        return {
            "total_projects": len(projects),
            "created": created,
            "updated": updated,
            "synced": synced
        }

    def _render_passport(self, proj: Dict[str, Any]) -> str:
        """Renders canonical markdown passport for Island 9."""
        return f"""---
title: "{proj['name']}"
project_id: "{proj['id']}"
island_id: 9
realm: "brain"
category: "{proj['category']}"
status: "{proj['status']}"
source_path: "{proj['path']}"
tags:
  - xcode
  - ios
  - project
  - island-9
sticker: lucide//gamepad-2
color: var(--mk-color-purple)
---

# 🎮 {proj['name']}

> **Категория:** {proj['category']}  
> **Статус:** {proj['status'].upper()}  
> **Платформа:** {proj['platform']}  
> **Расположение исходников (Muscle Realm):** `{proj['path']}`  

---

## 🎯 Описание и Концепция

{proj['description'] or 'Мобильный проект / игра для экосистемы Apple.'}

---

## 🛠️ Архитектура и Сборка

| Параметр | Значение |
|---|---|
| **Стек технологий** | {proj['stack']} |
| **Xcode проект (.xcodeproj)** | `{'Да' if proj['has_xcodeproj'] else 'Нет'}` |
| **Swift Package Manager** | `{'Да (Package.swift)' if proj['has_package_swift'] else 'Нет'}` |
| **Команда сборки** | `{proj['build_command']}` |
| **Команда тестов** | `{proj['test_command'] or '—'}` |

---

## 🧭 Связи и Навигация

- [[Nero/xcode/PROJECTS|📂 Реестр проектов Xcode]]
- [[Nero/xcode/Проекты_Xcode.base|📊 База проектов (Base)]]
- [[Nero/xcode/CONTEXT|← Назад в MOC Острова 9]]
"""
