# 🏛️ SKILL_MODULE_ABI v2.1 — Canonical Skill Architecture

> Standard ABI contract for all skills running within AnD os.
> Compact lint-enforced subset (validated by `validate_skill.py`). Full reference SSoT: `and_os/etc/SKILL_MODULE_ABI.md` — keep both in sync on any ABI change.

## 1. Modality
- **`EXECUTABLE_ENGINE`**: Active computational tools. Must contain `scripts/` with Python entrypoints accepting `--json` and `--help` — unless facade-bound to a shared `and_os/bin/` engine (then `probe_cmd` against the bound engine is the smoke canary; no local `scripts/canary.py` required).
- **`DECLARATIVE_KNOWLEDGE`**: Cognitive protocols, decision trees, and frameworks. Must contain `references/` with topic-specific markdown files.
- **`PROCEDURAL_AUTOMATION`** (26.11, 9-island resync): procedural protocols driving an EXTERNAL toolchain (e.g. Xcode/iOS via the `xcode_builder` facade) that own no local `scripts/` or `references/`; the executable contract lives in the bound external engine.

## 2. Frontmatter Contract
```yaml
---
name: <kebab-case-name>
description: "Use when ... (observable situation and intent)"
version: 1.0.0
lifecycle: ACTIVE
domain: <domain-label>   # free-form classification (the 52-skill base uses 17 values, e.g. system, production, health, gamedev; no enforced enum)
island: 1..9
context_tier: QUICK | WORK | STRATEGIC
facade_binding: sys_cli | cg_core | doc_cli | tracker_cli | xcode_builder | montage | agent-browser
allowed-tools: ["Read", "Write", "Bash", "Grep", "Glob"]
probe_cmd: "<canary shell command>"
---
```

## 3. Clean Architecture Invariant (Rule #35 & #50)
- **Reference Standard**: Strictly governed by the `dev-flow` §4 engineering standard (`and_os/lib/skills/dev-flow/SKILL.md`).
- All internal scripts must reside in `scripts/`.
- Zero silent exceptions (`except Exception: pass` is blocked).
- Maximum cyclomatic nesting depth <= 4 (<= 3 for business logic).
- Stateless execution: write mutations only to `and_os/var/` or via `ClosedLoopDispatcher`.
- Mandatory canary test in `scripts/canary.py` with execution latency < 500ms (facade-bound skills without local `scripts/` are exempt: their `probe_cmd` against the bound engine is the smoke canary).

---
[[Vault|← Vault]]
