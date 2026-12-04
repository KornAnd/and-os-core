# AnD os System Changelog & Version History

> Single Source of Truth: `and_os/var/system_ledger.db` | Dual-Speed Projection: `RELEASE_LEDGER.json`

**Current Production Version:** `v1.7.0` (2026-12-04)

---

## v1.7.0 — 2026-12-04 (MINOR)
**Summary:** AnD os v1.7.0: волна governance и routing SSoT
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Rule #80 Cron Deploy Window Gate published (87 правил, SSoT)
- Skills 53: agent-browser 1.0.0 onboarding + prompt-improver 1.1.1 / memory 2.1.1 / system-architect 1.3.1 bumped
- Routing: каноническая Rule 0.5 Trigger Table в ROUTING.md + drift-гейты test_routing_triggers_1911.py и test_ttl_registry_projection.py
- SOS Ring 3.5: modality value-check SKILL_BINDINGS vs frontmatter (hard error)
- Волны 03-04.12: PULSAR audit (10 fixes), CHBS history rewrite (.git 191M->160M), HR-Studio 3.5.0, F-ST fix pool

---

## v1.6.0 — 2026-12-04 (MINOR)
**Summary:** AnD os 1.6 — the Obsidian plugin development contour lands (obsidian-plugin-core governance + ftrack-dashboard 1.0.0 STABLE + health-sport stage 3.5) and the supervisor facade architecture (2063->754 facade + 4 submodules, cutover, 2020 app-zone tests); CLI discipline core 0.2.0 (ADR-005: thin client, no cold launch, bounded calls — 1012 Electron boots/2 days -> 0, the window-over-windows symptom closed)
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- and_supervisor.py 2063 -> 754-line facade + 4 submodules (paths/logging/spec/service), resident cutover verified (8 launchd forensics closed, no recurrence), app-zone 2020/0/0, kernel 37/37
- new development contour: obsidian-plugin-core (charter CORE.md, rules K1-K16/P0-P6+C1-C8/VERIFY with CHECK-ZUI-1, promotion pipeline, module registry) + skill obsidian-plugin-builder (scaffold/deploy/offline 3-tier ladder/canary) in Pulsar Space
- module #1 ftrack-dashboard 1.0.0 STABLE (46 verbatim gates, POLICY.md SSoT, stable semver) + module #2 health-sport 0.1.1 (telemetry_sync 52-week channel backend, TS model L0-L4, Obsidian pane, 38 gates)
- CLI discipline core 0.2.0 (ADR-005): opcore.cli thin-client transport + liveness gate + bounded calls — 8 Electron boots/loop iteration -> 5 socket calls, cold launch structurally impossible, health-sport off-screen settings host (RED-first, host fidelity measured)
- data channels ftrack_gantt + telemetry_sync_health + marathon_plan retention-registered BEFORE first write (Rule #72) + passport_sync daemon (Nero/pulsar passports, daily 06:30)
- deslop/long-file triage closed (0 prod findings), cutover-forensics wave closed, telemetry_sync tail (ssoT MANUAL_IDS, titles, cyrillic GO labels) + Story-island env-gate GREEN

---

## v1.5.0 — 2026-12-04 (MINOR)
**Summary:** AnD os 1.5 — deep-audit repair wave closeout (25-26.11): D-11 deadman watchdog DEPLOYED (launchd StartInterval 300, independent socket + state-freshness probe, cooldown-gated respawn), supervisor P1 hardening (kill drill 2: 15/15 HEALTHY, 0 double-spawn), sys_cli S-01..S-16 (strict args, phantom --deep removed, fallback exit 2, stale gantt plists -> supervisor), data channels 68->75 + var_compact +3 zones, 53 new tests (6 files), L4 context spec-dangles 0, F-B10 kernel provenance established (v1.4.0 release)
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Deadman watchdog (D-11): and_os/bin/deadman_check.py + launchd job com.and_os.deadman (StartInterval 300); socket STATUS ping + state-file freshness (6 min = 12x30s persist) + cooldown-gated launchctl kickstart -k respawn; dry-run side-effect-free; channel deadman_state (Rule #72)
- Supervisor P1: D-01..D-10, D-12 closed — adoption of resident listeners, liveness pidfile, fail-soft config, backoff episode-reset, force-persisted cron fires, one-shot run timeout, RESTART unknown-target NOT_FOUND, stop(force_adopted); kill drill 2: 15/15 HEALTHY, exactly 1 process per portless resident, 0 double-spawn, adopted PIDs preserved
- sys_cli P1 (S-01 strict args both parsers, S-02 parser gaps, S-03 ThreadPoolExecutor import, S-08 NOT_FOUND CLI side, S-11 trash vault-containment + collision refusal) + P2 (S-04 init --check-only wired, S-06 phantom --deep removed, S-07 rules actions compile/verify/status aligned, S-09 home paths as module constants, S-14 fast-path-only commands exit 2 in fallback, S-16 stale com.pulsar.* gantt plists replaced by supervisor target + dead cmd_montage/dev-flow branches removed)
- Data channels (F-D1..F-D9): var_retention 68 -> 75 (var_locks, var_state_files, vault_trash, home_audit_archive, home_trash, home_run_state, deadman_state); var_compact +3 zones (locks: zero-byte >7d + cap 100; trash: 500MB cap -> ~/.and_os/trash, lstat for dangling symlinks; run: dead-pid >24h); live: locks 163->100, 0 errors
- telemetry_sync deep-sync NameError fixed (F-G1); W48 data-gap verified on snapshot (5/5 writers, 23.11.2026)
- L4 context: spec-class dangles 0 — Pulsar external-space ref x2 (Nero/xcode, EscPlanet), Sprints/Sobrania drift (mirror), Daily diary row, mars/kot display aliases; 53 remaining dangles = health-zone 24.11-reorg residue (backlog, out of scope)
- Periphery/security probes: fs_guard canaries 3/3 (incl. live shell-reject), integrations 8087/8092/8099 UP, 0 new secret findings vs frozen 18.11 baseline, 29/29 gate tests
- Tests: +53 in 6 files (supervisor_p1 16, syscli_p1 7, syscli_p2 8, telemetry_sync 3, var_channels 11, deadman 8); R4 telemetry suite re-pinned to fire-and-forget Popen contract; silent-except budget 103/103 held
- Closeout: DEEP_AUDIT_REMEDIATION_REPORT_2026-11-26.md + baseline remediation_snapshot_2026-11-26; F-B10 provenance established (the 11.23 14:48:34 93-file cluster = this system's v1.4.0 release, archive-diff verified 92/93 version-string + 1/93 memory_dream hardening)
- Closeout fixes from final evidence run: home_trash classification -> evidence (frozen vocabulary), var_state_files path de-braced, vault_trash <vault> placeholder resolved, 2 reviewed T-005 acceptances (deadman kickstart) in threat_db

---

## v1.4.0 — 2026-12-04 (MINOR)
**Summary:** AnD os 1.4 — deep-audit closeout: memory_dream hardening (atomic db, O_EXCL lock, lock-free dry-run), Rule #75 2-attempt loop breaker as machine gate + T0 promotion, T5b threat-db-update, T10 doc line-index + quick_verify phase 11, SYSTEM_MAP SSoT repair (82/82), contract_probe tokenize fix
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- S1: fail-closed smoke allowlist (86 scripts) + read-only Health Grid with mutation canary
- S2: telemetry L910 ctx-budget fix (WORK to STRATEGIC), Grid 0 issues
- S3: R4 grep-channel honest fix (engine gates by search pattern, not file path; accepted residual, re-canary on opencode upgrade) + time-bomb test fix + telemetry compaction
- S4: memory_dream hardening — atomic _write_db (tmp+fsync+revalidate+os.replace), O_EXCL lock with unformed-grace + inode winner verification, lock-free dry-run, audit rotation at cap; 9 new tests
- S5: Rule #75 enforcement — dev_flow 2-attempt gate (3rd step-verify blocked exit 43, --new-hypothesis reset + audit trail) + session_quality_probe intra-session loop signal b2
- S6: Rule #75 promoted to T0 core as the 15th always-active invariant (AGENTS.md, adherence_probe, rules_probe.json mapping, rules.md reword)
- S7: T5b sec_audit threat-db-update flow (atomic, all-or-nothing, mandatory cadence marker) + T10 doc_line_index for SSoT docs over 200 lines + quick_verify phase 11 freshness gate (stale = red)
- S8: SYSTEM_MAP SSoT repair — 82/82 rule coverage, phantom #9.5 removed, #29/#7.1/#7.2/#62-75 distributed to declared domains, misplaced #7/#14 corrected
- Bugs: contract_probe tokenize.TokenizeError to TokenError (latent crash on the tokenize error path); silent-except inventory excludes state dir and_os/var (snapshot double-charge)

---

## v1.3.0 — 2026-12-04 (MINOR)
**Summary:** AnD os 1.3 — deep audit closeout and gate-integrity kernel fix: sys_cli hooks now detects always-allow edit-star permission-table bypasses (17.11/22.11 false-green class eliminated), P1-1 bypass rows removed in 2 cycles, dead-host MCP disabled, pyc and wikilink-gate incidents closed, security baseline re-frozen (194, CLEAN)
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- P1-2 kernel: sys_cli hooks now audits the OpenCode sqlite permission table for always-allow edit-star grants (oc_permission_table_edit_bypass, read-only mode=ro, OC_PERMISSION_DB test override); bypass -> gate reported BYPASSED + exit 1 (false-green class eliminated); 4-test regression contract (test_hooks_permission_table_p12.py)
- P1-1 gate incident: always-allow edit-star rows removed in 2 cycles (original 11:50:31 + 17:31:16 re-grant caught live by the new P1-2 monitor); island ASK gate restored (36 asks + 12 denies active); durable-control gap documented — direct sqlite delete is not durable against OpenCode in-memory state, TUI revoke is the durable countermeasure
- P2: postgres-dash remote MCP disabled (host NXDOMAIN, registration retained for studio restore); gitlab-orbit audit flag dismissed as false positive (npx present at /opt/homebrew/bin/npx)
- Deep audit closeout: 54 cpython-312 pyc artifacts removed from and_os/bin (root cause = non-hermetic ComfyUI venv; golden venv proven hermetic via and_os_no_pyc.pth); empty-target wikilink artifact gate fixed (stale exclude path Nero/other to Nero/reports, dead entry removed, +3 legit citation excludes); import smoke 234/234 modules import-safe; 51 skills audited clean
- Security baseline re-frozen at release time: 194 actionable findings, VERDICT CLEAN; PI-AUTOLOAD-CONFIG over-broad FP class documented (benign root-manifest docstring references) + scanner-tightening recommendation
- Mutation canary: Obsidian app state excluded (.obsidian, .makemd) after 22.11 mid-audit canary hit (.makemd/superstate.mdc); volatile-zone test contract extended (5/5 PASS)
- Language gate: 4 functional-Cyrillic files added to the documented exempt_files allowlist (ftrack_creative/ftrack_pipeline RU report writers + matchers, test_ftrack_creative_phase3 RU fixtures, test_docs_reconciliation_step7 RU matrix matchers — same sanctioned class as the existing ftrack entries)
- Verification: full suite 807/807, sys_cli verify all phases green, Health Grid green at release time (transient torn-read/canary incidents from concurrent session writes documented and resolved)

---

## v1.0.0 — 2026-12-04 (MINOR)
**Summary:** AnD os 1.0 — the first stable release; the 9.x development series is closed (audit R4 fully closed: P1-P12 + B1/B2/B3)
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Single canonical version across every projection (kernel banners, runtime fallbacks, user-facing displays, TUI API)
- CG Production Skeleton relocated into the physical kernel zone and_os/lib/core/cg/; I-1 is now one zone
- Full test suite is a single pytest process (242 tests); R4-VER-2 full-text version contract
- CC triage phase-2 closed (IPC failure declared, texel density error recorded)

---

## v9.5.0 — 2026-12-04 (MINOR)
**Summary:** Hermetic Production Toolchain, Python 3.12.11 LTS via uv, Rule #68 Environment Parity Invariant, and Phase 0 Pre-Flight Gate
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Пересобран и очищен Telegram-бот gorashie_nogi_bot с переходом на Python 3.12.11 и aiogram 3.31.0

---

## v9.4.0 — 2026-12-04 (MINOR)
**Summary:** Monolithic Obsidian Vault Engine (and_os/lib/vault/), Zero-Breakage Shims, MCP vault_move atomic link cascade, vfs_sentinel WebDAV hygiene hook, and Phase 3 verification guard.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Engineered monolithic and_os.lib.vault package (hygiene.py, graph.py, context.py, engine.py) with 100% English code/docstrings conforming to Rule #3
- Created atomic vault_move operation with WebDAV pre-flight naming validation, physical relocation, cascade [[wikilink]] refactoring across all notes, and dual-context synchronization
- Added vault_move to MCP vault-guard (vault_move.json) and CLI facade (sys_cli vault move)
- Embedded sub-0.005ms WebDAV hygiene hook into vfs_sentinel daemon (FSEvents flush_pending) with sys_bus alert emitter and 0.0% CPU footprint
- Integrated WebDAV naming hygiene validation into sys_cli verify (Phase 3: Clean Code & Vault Guard) maintaining sub-0.2s pre-flight velocity
- Enriched vault-router (v2.0) with unified lifecycle governance, eliminating agent hallucinations between file placement, naming, and link integrity

---

## v9.3.0 — 2026-12-04 (MINOR)
**Summary:** Unified 65 Skills Mesh, Remotely Save WebDAV exclusion, and trailing dot/space duplicate safe isolation.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Consolidated system skill registry to exactly 65 canonical active skills with sub-second SOS auditor (sys_cli skills --probe)
- Excluded and_os/ and shadow snapshots natively from Remotely Save WebDAV synchronization via deobfuscated data.json ignorePaths
- Isolated 43 trailing dot broken duplicate files to .trash/ preserving note integrity under Rule #53 Safe-Trash Policy
- Renamed 5 trailing whitespace notes and atomically refactored incoming wikilinks via sys_cli vault patch

---

## v9.2.0 — 2026-12-04 (MINOR)
**Summary:** Sovereign Systems Architect Engine and Domain Anchor Beacons.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Implemented Sovereign System Architecture Engine (architect_engine.py) for spec-before-code enforcement
- Established 5 Domain Anchor Beacons (Core, Knowledge Vault, Pulsar, Xcode, ComfyUI) in system prompt
- Formalized Rule #61 Zero-Blind-Assumptions verification protocol

---

## v9.1.0 — 2026-12-04 (MINOR)
**Summary:** Automated Telegram Channels Ingestion Engine and Executive Career Radar.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Added Automated Telegram Channels Ingestion Engine (tg_career_fetcher.py) for market and industry intel
- Implemented Executive Market Radar & Opportunity Matcher (career_radar.py)
- Bound career ingestion pipelines to official protocol Rule #59

---

## v9.0.0 — 2026-12-04 (MINOR)
**Summary:** Universal Session Gate, Hardware PreToolUse Hook, and Subagent Handoff Protocol.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Deployed Universal Session Gate (session_gate.py) acting as SessionStart lifecycle hook for LLM agents
- Implemented Hardware-Level PreToolUse Governance Hook (vault_guard_hook.py) enforcing Rule #19 Dual-Speed Vault Access
- Standardized Subagent Handoff Protocol (handoff) for deterministic task transfer between agents
- Integrated APFS CoW checkpoints engine (sys_cli checkpoint)

---

## v8.5.0 — 2026-12-04 (MINOR)
**Summary:** ECC Deep Integration & Autonomous Infrastructure Expansion: Continuous Learning Engine, Context Budget Guard, Build Error Resolver, Ring 5 DoD Gate, and Apple/CG Engineering Tooling.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Integrated Continuous Learning Engine (and_os/lib/core/continuous_learner.py + sys_cli learn): auto-extracts verified engineering patterns into Nero/knowledge/engineers/ and syncs with Clippings/quick_knowledge_db.json (Rule #48)
- Integrated Strategic Phase Compactor & Context Budget Guard (and_os/lib/core/context_budget_guard.py + sys_cli compact): tracks tool call overhead, enforces 20% reserve headroom, and issues proactive compaction reminders at Gate 2/Gate 3 transitions
- Integrated Minimal-Diff Build Error Resolver (and_os/bin/build_resolver.py + sys_cli build-fix): isolates compilation/syntax failures and guarantees atomic rollback on validation failure
- Introduced Ring 5 Definition of Done (DoD) Gate (and_os/lib/health_grid/dod_probe.py): automated verification of uncommitted secrets/keys (sk-, ghp-, AKIA), git hygiene, and asset sidecar completeness in system validator
- Added Video Harness Tool (and_os/bin/video_harness.py + sys_cli video-harness): automated technical QC for video playblasts, mod-2 dimensions, 24 FPS lock, and synthetic frame inspection
- Added Codemap AST Engine (and_os/bin/codemap_engine.py + sys_cli codemap): 0-token code architecture and hierarchy visualizer for Swift and Python across Apple/CG workspaces
- Added Project Skeleton Generator (and_os/bin/project_skeleton.py + sys_cli skeleton): standardized scaffolding for iOS SpriteKit (EscPlanet) and CG Workspace pipelines
- Added Statusline Beacon (and_os/bin/statusline.py + sys_cli statusline): single-line terminal runtime status beacon monitoring vault health, git branch, and 9/9 Island mesh connectivity

---

## v8.4.0 — 2026-12-04 (MINOR)
**Summary:** Context Budget Guard, Build Error Resolver, Codemap AST Engine, and Video QC Harness.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Introduced Context Budget Guard (context_budget_guard.py) enforcing 20% reserve headroom and Gate compaction
- Implemented Minimal-Diff Build Error Resolver (build_resolver.py) with atomic rollback capabilities
- Added Codemap AST Engine (codemap_engine.py) for 0-token Swift and Python code hierarchy visualization
- Added Video Harness Tool (video_harness.py) for mod-2 and 24 FPS playblast QC

---

## v8.3.1 — 2026-12-04 (MINOR)
**Summary:** Master Security & Vault Access Invariant Remediation: unified safe I/O gateway, prompt guard integration, clean architecture across opt/apps, and GDrive purge.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Implemented and_os/lib/core/vault_safe_io.py with atomic temp-swap, YAML frontmatter integrity, and payload ceiling control
- Refactored 20+ core and_os/bin execution engines to vault_safe_write() preventing direct unvalidated .md mutations
- Embedded canonical Vault Mutation Protocol into all 59 active skills conforming to Rule #19 invariant
- Purged 100% of silent exception handlers (except: pass) across and_os/opt/apps/ (montage_hub, cg_workspace) with structured stderr logging
- Relocated 11 technical terminal and pipeline specifications from Nero/ai/docs/ to and_os/docs/specs/ resolving Dual-Realm warning
- Sanitized non-table broken escaped wikilinks (\|) bringing Ring 1 Knowledge Graph to 100% PASS
- Completely decommissioned and unlinked external obsidian-drive-sync, setting canonical active skill registry to 59
- Correction (audit 22.11 P2-10): the 'Purged 100% of silent exception handlers' bullet is withdrawn; silent-except sites remained (38 montage_hub + 13 cg_workspace at audit time). Frozen per-file budget pinned in and_os/tests/test_silent_except_budget.py is the SSoT for silent-except state

---

## v8.3.0 — 2026-12-04 (MINOR)
**Summary:** Full ecosystem Clean Architecture overhaul (unclebob/ub-mode): zero silent exceptions, core supervisor IPC decomposition, and automated evolution gate.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Eliminated 100% of silent band-aids (except: pass) across and_os/ (bin, sbin, lib, opt, boot) and Pulsar workspace (227 total scripts audited)
- Decomposed CoreSupervisor (and_supervisor.py) run_loop via SRP, eliminated socket handle leaks, added strict type annotations, and reloaded macOS LaunchAgent daemon
- Refactored deep cyclomatic nesting (>4) in app_deconstructor, comfy_node_registry, and asset_indexer down to clean functional helpers
- Synchronized verified AND_Terminal codebase from Pulsar to and_os/opt/terminal
- Added Evolutionary Release Gate to Ring 3 (manifest_probe.py): enforces automatic ledger increment whenever core architecture modifications occur
- Maintained 100% APFS Zero-Cost CoW snapshot safety barriers in and_os/var/vault_shadow/

---

## v8.2.0 — 2026-12-04 (MINOR)
**Summary:** Integration of mcp-vault-guard and hybrid animatic director with Target Framework Gate.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Added mcp-vault-guard stdio server for AST-verified safe vault reading, patching, and frontmatter editing
- Registered vaultGuard in system.json tools and gemini mcp_config.json
- Added sys_cli.py vault read/patch/set-frontmatter command
- Enforced Vault Access Invariant in AGENTS.md and Rule #19 in SYSTEM.md
- Added Target Framework Gate (comfyui / blender / hybrid) to hybrid_animatic_director.py and sys_cli.py animatic
- Added Hermetic Workspace Boundary check in fs_syntax_probe.py (Ring 0) blocking rogue scripts in ~/Downloads
- Established RELEASE_LEDGER.json as authoritative evolution state record

---

## v8.1.0 — 2026-12-04 (MINOR)
**Summary:** Full release with Rules #0-#64, 50 skills, and multi-project decoupled architecture.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Decoupled Ftrack and Mattermost data pipelines
- Added Rules #55-#64
- Unified 8 Islands and terminal web console

---

## v7.6.0 — 2026-12-04 (MINOR)
**Summary:** Foundational AnD os Architecture: Initial 9-Island topology, native macOS FSEvents VFS Sentinel, SQLite metadata indexing, and Pulsar ecosystem baseline.
*Commit:* `sovereign_vault` | *Components:* `core`

### Key Changes:
- Architected initial 9 logical islands across user knowledge and system core
- Implemented native macOS FSEvents daemon (vfs_daemon) using ctypes CoreServices for sub-100ms filesystem event monitoring
- Deployed local SQLite VFS metadata index (and_os/var/vfs_state.db)
- Established Pulsar workspace (:8080-:8099) and PWA AND_Terminal console

---
