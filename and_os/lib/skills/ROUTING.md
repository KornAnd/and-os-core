---
name: ROUTING
description: "Central skill routing atlas: domain -> core skills -> file scopes -> on-demand extension skills. Governed by 9 Logical Islands and cross-island bridges."
tags:
  - nero
  - skills
  - system
  - routing
lifecycle: ACTIVE
ttl: STATIC
version: 2.2.0
reviewed: 2026-11-26
---

# ROUTING — Domain → Core → Scope → Extensions

**Central Routing Specification.** Replaces isolated keyword guesswork with a disciplined two-tier model:

1. **Task Domain** (Primary — Rule №0.5).
2. **Domain Core** — Default primary skills activated FIRST.
3. **Operational Scope** — Filesystem directories where domain assets and state reside.
4. **Extensions** — Secondary supporting skills loaded strictly on-demand or upon explicit prompt.

Invariant: **Core first. Extension only if the task demands it** (specialized artifact type, narrow query, or auxiliary validation step). Never scan all skills indiscriminately — inspect only the target domain core + relevant extension.

---

## 9 Logical Islands & Skill Topography

All domains and skills map directly to the **9 Logical Islands** (`[[and_os/etc/ISLANDS_ROUTER|ISLANDS_ROUTER.md]]`), interconnected via cross-island transit bridges:

| Island | Domain Focus | Core (Primary, Default First) | File Scopes | Extensions (On-Demand) | Cross-Island Bridges |
|:---:|---|---|---|---|---|
| **Island 1** | **Knowledge Base (Clippings & CG Articles)** | `clipping-finder` / `cg-content` | `Clippings/`, `Tags/`, `CG_core/Статьи/` | `deep-research`, `memory`, `book-pipeline` | 🌉 Accessible across ALL islands for industry grounding and proven frameworks |
| **Island 2** | **Consulting & Media (CG_core)** | `cg-content` | `CG_core/` (incl. `Статьи/`), `Industry/`, `Nero/cg_core/` | `cg-core-consulting`, `teach-hub`, `clipping-finder` | 🌉 Ingests case studies from **Island 5** (Studio); transfers B2B enterprise leads to **Island 3** (Ta-Bu) |
| **Island 3** | **Startup Incubator (Ta-Bu)** | `ta-bu-plan` | `Ta-Bu/`, `Nero/ta_bu/` | `investor-outreach`, `negotiation` | 🌉 Incubates software products for **Island 7** (Pulsar); sources narrative IP from **Island 4** (Story) |
| **Island 4** | **Narrative & Books (Story / Book)** | `story-dev` / `book-pipeline` | `Story/`, `Book/`, `Nero/story/` | `clipping-finder`, `higgsfield-seedance-prompt` | 🌉 Supplies shot explications and asset bibles directly to **Island 7** (3D Pulsar & CG) |
| **Island 5** | **Studio Production (Studio)** | `status-report` / `ftrack-sync` | `Product/Projects/*`, `Studio/`, `Tasks/` | `meetings-hub`, `employee-hub`, `weeek-hub`, `mattermost-sync`, `board-analyzer`, `houdini-bridge` | 🌉 Hands off shot specifications to **Island 7**; supplies empirical case studies to **Island 2** |
| **Island 6** | **Governor & Health (Nero Core)** | `health-hub` (sys_cli.py — facade, not a skill) | `Nero/profile/`, `and_os/lib/skills/`, `Nero/ai/` | `portfolio-summary`, `tax-compliance`, `task-graph`, `system-audit`, `goal-system`, `training-hub`, `uc-diet-planning`, `career-radar` | 🌉 Central Governor: monitors health, personal strategy, wealth, career radar, rule governance, and hardware resources |
| **Island 7** | **Engineering & 3D (Pulsar Apps & CG)** | `cg-pipeline` (`cg_core.py`) / `dev-flow` | `and_os/opt/apps/`, `./pulsar/` (incl. `shared/`), `and_os/opt/apps/cg_workspace/` | `cut-suite`, `comfy-studio`, `temporal-consistency-guard`, `api-contract-generator`, `ui-inspector`, `agent-browser`, `openmontage-builder`, `higgsfield-seedance-prompt` | 🌉 Ingests storyboards from **Island 4**; delivers real-time production dashboards to **Island 5** |
| **Island 8** | **System Core & Terminal (and_os)** | `system-architect` (sys_cli.py — facade, not a skill) | `and_os/bin/`, `and_os/opt/terminal/` | `file-lifecycle`, `obsidian-bases`, `obsidian-plugin-builder`, `external-skills-gateway`, `github-ops`, `skill-creator`, `skill-router`, `context-compressor`, `system-audit`, `ai-rule`, `document-hub`, `llm-council`, `prompt-improver`, `reverse-engineer-anything` | 🌉 Sovereign microkernel, rules compiler, and AST governance controlling system bus across all islands |
| **Island 9** | **Mobile App & Game Engineering (Xcode / iOS)** | `ios-game-builder` | `Nero/xcode/`, `./xcode/` (the actual mount) | `ios-game-builder` (the skill) + the Xcode CLI (`swift test`, `xcodebuild`, `xcrun simctl` — CLI tools, not skills) | 🌉 Ingests 2D/3D sprites from **Island 7**; narrative from **Island 4**; MVP tracking from **Island 3**; dev accounts from **Island 6** |

---

## Universal Meta-Skills (Cross-Domain Dynamic Loading)

| Skill | Activation Trigger |
|-------|--------------------|
| `task-graph` | Any complex or multi-phase task (DAG compilation, skill/script binding, Mermaid rendering, Canvas export, swimlane concurrency) |
| `dev-flow` | Software engineering, bug fixes, refactoring across Pulsar and `and_os/` (modular pipeline, test-driven validation, Stop-on-3 circuit breaker, clean-code standard) |
| `reverse-engineer-anything` | Deep binary inspection, decompilation, SQLite and Electron/ASAR reverse-engineering via REA substrate (`sys_cli reverse`), plus 4-pillar deconstruction of unfamiliar codebases and services into C4 architecture blueprints (`app_deconstructor.py`) |
| `llm-council` | High-stakes architectural or product decision-making, pressure-testing alternatives (5-persona advisory council with veto checks) |
| `document-hub` | Ingestion and OCR parsing of PDF, Excel, Word, PPTX, or image text via MarkItDown across any domain |
| `prompt-improver` | Raw or voice-dictated prompts transformed into structured 5-block prompt specifications |
| `negotiation` | High-stakes dialogue, contract negotiations, budget defense, stakeholder feedback |
| `deep-research` | Deep multi-source investigation of a topic: internal Clippings pre-fill, web retrieval by parallel subagents, integrity-gated locator citations, confidence-graded RU report persisted to Clippings |
| `clipping-finder` | Fallback retrieval when domain triggers are ambiguous — queries the 262-note Clippings knowledge base (count verified 04.12) |

---

## Standard Execution Pipelines (Macro-Chains)

When an objective demands orchestration across multiple skills, adhere to established pipeline standards. Never maintain chain state solely in ephemeral context — persist state at each gate:

### 1. Health & Athletic Performance Pipeline
```
[New lab panels / Clinical reports / PDF / Biomarkers]
       │
       ▼
1. health-hub (telemetry extraction, clinical grounding, prescription verification)
       │  ➔ Artifact: Nero/profile/health/<patient>/<patient>_diagnostics.md
       ▼
2. medical_gate.md (numeric safety thresholds: ferritin, TSH, resting HR, inflammation)
       │  ➔ Status: CLEARED / RESTRICTED / CLINICAL_REVIEW
       ▼
3. training-hub M2 (calibrate training volume, heart rate zones, Half Ironman periodization, medical gate)
       │  ➔ Artifact: Weekly training schedule / microcycle plan
       ▼
4. training-hub M1 (benchmark actual autonomic adaptation: resting HR, HRV, sleep quality, Body Battery)
```

### 2. Studio Production Management Pipeline
```
[Production task tracker data / Weekly milestone quota]
       │  ➔ Data: ftrack CSV (remote) | the LOCAL kernel snapshot ~/.pulsar_cache/tracker/snapshot.json (and_os/opt/tracker — the CHBS production truth; read-only 0-network channel; registry: Nero/pulsar/INDEX.md row 6)
       ▼
1. ftrack-sync (CSV export ➔ local parser ➔ shot/asset/latency analytical delta)
       │  ➔ Artifact: Nero/work/<project>/ftrack_status_*.md
       ▼
2. status-report (executive multi-department audit: progress trends, single points of failure)
       │  ➔ Artifact: Product/Projects/<project>/Analysis_*.md
       ▼
3. weeek-hub (sprint board synchronization and task grooming)
       │  ➔ Verified action items
       ▼
4. meetings-hub (structured meeting minutes with assigned owners and hard deadlines)
```

### 3. Thought Leadership & Content Pipeline
```
[Thesis topic / Industry bottleneck / Core insight]
       │
       ▼
1. clipping-finder (query proven models and literature in Clippings/)
       │  ➔ Extracted frameworks and citations
       ▼
2. story-dev / cg-content (dramaturgy: 3-act structure, hook, narrative tension, actionable conclusion)
       │  ➔ Draft article in Russian
       ▼
3. cg-content (M2: translation and adaptation into executive conversational English for LinkedIn)
       │  ➔ EN article version
       ▼
4. file-lifecycle (persist in CG_core/Статьи/ and update CONTEXT.md navigation maps)
```

### 4. Startup & Venture Incubation Pipeline
```
[Product initiative / Commercial lead / Investor outreach]
       │
       ▼
1. ta-bu-plan (12-domain audit, unit economics, strategic milestone roadmap; Mode 4 — production budget, shot quota, resource breakdown)
       │  ➔ Calibrated startup master plan + financial ledger model
       ▼
2. investor-outreach (personalized pitch deck, institutional grant/venture proposal)
       │  ➔ Formal communication draft
       ▼
3. negotiation (interest polyhedron mapping, objection redirection, Sun Tzu / Voss tactical tools)
```

### 5. System Maintenance & Autonomous Healing Pipeline
```
[Scheduled maintenance or significant architectural refactoring]
       │
       ▼
1. system-audit (deep audit across 6 Rings of Health Grid: AST contracts, links, version drift, manifests)
       │  ➔ Diagnostics report in and_os/var/system_health.json
       ▼
2. sync_context.py (automatic validation and link repair across 75 CONTEXT.md files (count verified 04.12))
       │  ➔ Synchronized navigation topology
       ▼
3. telemetry (record calibrated telemetry metrics in telemetry.md)
```

### 6. 3D & Hybrid CG Production Pipeline
```
[Concept art / Sketch / Production asset specification]
       │
       ▼
1. task-graph (DAG task decomposition, ID binding, concurrency swimlanes)
       │  ➔ DAG plan and milestone control matrix
       ▼
2. cg-pipeline / asset_builder (procedural mesh generation, 10-bone armature rigging, material setup)
       │  ➔ DoD Gate 1: validator.py (Scale=1, Armature Standards, zero missing libs)
       ▼
3. layout_assembler (shot assembly, Library Overrides, camera lens setup 24/35/50/85mm)
       │  ➔ DoD Gate 2: external link integrity verification
       ▼
4. comfy-studio / comfy_bridge (hybrid generative validation: Depth/Normal pass checks, PBR textures)
       │  ➔ DoD Gate 3: form and consistency verification (Low-VRAM / Offline headless mode)
       ▼
5. preview (internal step of the cg-pipeline: render frame preview, emit chat report, GUI strictly On-Demand — not a separate skill, the 02.12 audit F-Q)
```

---

## Cross-Domain Competency Transfer Matrix

When the operator applies professional mastery from one domain to another, enforce data isolation boundaries:

| Competency Source (Donor) | Target Domain (Recipient) | Transferred Frameworks & Skills | Data Isolation Boundary |
|---|---|---|---|
| **Studio (Production)** | **Ta-Bu Studio (Startup)** | `ta-bu-plan` Mode 4 (estimates), `status-report` (reporting structure), `employee-hub` (grading model) | **Commercial Isolation:** Transfer formulas, logic, and milestone structures; strictly prohibit leaking confidential studio artist rates or signed studio contracts. |
| **Studio (System)** | **CG_core (Consulting/Brand)** | `system-audit`, `file-lifecycle`, studio pipeline standards | **Generalization:** Insights delivered as anonymized principles and architectural models without studio NDA details. |
| **Narrative (Story)** | **Ta-Bu (IP/SaaS) & Book** | `story-dev` (3-act structure, loglines, character arcs) | **Unified Canon:** Narrative universes (ChudoBus, Zhest) develop synchronously across script, pitch deck, and book drafts. |
| **Negotiation (Skills)** | **Universal Across All Domains** | `negotiation` (Harvard model, Voss, OODA, stratagems) | Pervasive competency: deployed when pitching Ta-Bu investors, aligning studio leads, or closing education partners. |
| **Personal Strategy (Growth)** | **All Projects (P1–P5)** | `goal-system` (M2: 25-goal balancing) | Synchronizes weekly operational focus in `Diary/` with overarching 20-year roadmap. |

**Governing Transfer Law:** *«Transfer the algorithm, structure, and mental model, but keep empirical data of each project strictly isolated.»*

---

## Execution Guide for Autonomous Agents

```
Task Received
 └─ 1. IDENTIFY domain (from 9 Logical Islands above)
 └─ 2. LOAD domain core skills (core skills are immediate candidates)
 └─ 3. SELECT single primary skill matching the narrowest objective (Rule №12)
 └─ 4. If core is insufficient (specialized artifact type) → ATTACH extension skill
 └─ 5. Universal tools (OCR / Excel / YT / Prompt) → load strictly on-demand
 └─ 6. Ambiguous domain/trigger → fallback to clipping-finder
```

---

## Capability-Failure Fallback Ladder (added 09.12, post-OCR incident)

A direct tool/model failure ("cannot read image", "format unsupported",
"no such tool") is **NOT a task blocker — it is a routing signal**. Rule №0.5
applies WITH FULL FORCE at the failure moment (the most common miss: the
capability error short-circuits the skill check). Before reporting ANY
limitation to the user, run the ladder:

1. **`document-hub`** — the universal file gateway, the FIRST stop for any
   file-reading failure: `doc_analyze.py <file> --ocr` (PNG/JPG, tesseract
   rus+eng), `--pages`/`--tables` (PDF), `--sheet` (XLSX), Google Sheets via
   `export?format=xlsx`; `convert_doc.py` for Markdown normalization.
2. **`sys_cli find "<capability>"`** — Pre-flight memory: known pitfalls and
   verified solutions (e.g. the `capability-failure-fallback-ladder` entry).
3. Only THEN report the limitation — and only WITH the evidence that steps
   1–2 were attempted (Rule №61: the report carries the physical log).

The incident: 09.12 — "the model cannot read images" was reported without
the skill check; Andrei's correction → the screenshot OCR'd via ONE command
(`doc_analyze.py --ocr`). The ladder is the standing fix.

## Anti-Triggers & Invariants

- Once a domain is identified, skills belonging to UNRELATED domains must not be triggered solely due to coincidental keyword matches.
- If domain core covers the scope, do NOT attach extension skills.
- If domain data files are absent from prompt and context, do not invoke domain skill (Context Gate).

---

## Meta & System Skills Cross-Domain Matrix

All 53 skills across the architecture are fully mapped to their respective Islands and execution tools:

| Skill | Architectural Role / Domain | Island Binding | Tool / Execution Script | Triggers & Keys |
| :--- | :--- | :---: | :--- | :--- |
| `skill-router` | Primary arbiter for selecting Primary skill | ⚡ Island 8 / Core | `and_os/lib/skills/ROUTING.md` | select skill, task route, routing |
| `skill-creator` | Ring 0 canonical meta-skill & compiler for skills | ⚡ Island 8 / Core | `and_os/lib/skills/skill-creator/` | create skill, validate skill, lint skill, skill ABI |
| `context-compressor` | Context budget compression (Rule №44) | ⚡ Island 8 / Core | `and_os/bin/context_bundler.py` | compress context, context budget, bundle |
| `memory` | Closed-loop memory: pre-flight recall, post-flight learn, memory diet + ADR decision records | 📚 Island 1 | `sys_cli find/learn` + `Nero/profile/my/decision_log.md` | save knowledge, promoter, crystallize, decision log, ADR |
| `goal-system` | Full goal cycle: SMART goal setting (M1), achievement audit of 25 goals + P1-P5 (M2), /goal launch engineering (M3) | 🧠 Island 6 | `Nero/profile/growth/` | goal, SMART goals, 25 goals, annual plan, goal audit, /goal |
| `mattermost-sync` | Channels summarization in Mattermost | 🎬 Island 5 | `and_os/bin/mattermost_sync.py` | mattermost chats, team sync, channel digest |
| `board-analyzer` | Parses and analyzes VISUAL boards (Canvas, Miro, FigJam) — the Weeek board workspaces are `weeek-hub` scope (the 02.12 audit F-Q trigger fix) | 🎬 Island 5 | `and_os/bin/board_parser.py` | task board, kanban, task blockers |
| `openmontage-builder` | Autonomous video editing studio (FFmpeg) | 💻 Island 7 | `and_os/lib/skills/openmontage-builder/` | video editing, assemble clip, video script |
| `higgsfield-seedance-prompt` | Neural animation and video prompts | 💻 Island 7 | `and_os/lib/skills/higgsfield-seedance-prompt/` | seedance, video prompt, video generation, higgsfield |
| `ai-rule` | Validates system rules and compiles prompts | ⚡ Island 8 | `.opencode/rules.md` | AI rule, system prompt, rule validation |
| `teach-hub` | Interactive pedagogical trajectory | 🎙️ Island 2 | `Industry/Game4Art/` | teach me, learning path, step-by-step lesson |
| `uc-diet-planning` | Medical menu and nutritional protocol for UC | 🧠 Island 6 | `Nero/profile/health/` | UC diet, the patient menu, gut soothing diet |
| `health-hub` | Health diagnostics hub: diagnostics (full/lab/protocol) + cross-domain clinical synthesis, training clearance | 🧠 Island 6 | `sys_cli health` | health synthesis, lab panels, training clearance, biomarker cross-analysis |

---

## Rule №0.5 Trigger Table (SSoT, Rule №55)

Canonical trigger reference declared by Rule №0.5 (`.opencode/rules.md`). One row per skill: the primary trigger key (derived from the frontmatter `description` — the injected routing surface) and the disambiguation cross-notes (skills referenced in the description). Drift control: `and_os/tests/test_routing_triggers_1911.py` (T1 header presence, T2 full disk coverage, T3 non-empty trigger keys, T4 cross-note drift). Created 04.12 (W-SKILLS-FIX-0412, X1) — the section was declared SSoT since 19.11 (R-7) but never materialized; `rules.md` wording is unchanged.
| `book-pipeline` | knowledge | 1 | ingesting book notes into actionable 8-block summaries, transforming business/management books into execution  | story-dev |
| `clipping-finder` | knowledge | 1 | searching across raw clippings, web extracts, and unstructured articles in Clippings/ to extract core insights | deep-research |
| `deep-research` | knowledge | 1 | conducting multi-source deep research on a technical or industry topic: outline with per-item fields, parallel | clipping-finder |
| `memory` | knowledge | 1 | orchestrating closed-loop memory in AnD os: running Pre-flight Recall to retrieve negative constraints, Post-f | — |
| `cg-content` | media | 2 | drafting thought-leadership articles, case studies, analytical breakdowns, batch CG marketing assets, shot bre | deep-research |
| `cg-core-consulting` | consulting | 2 | auditing animation studio pipelines, diagnosing production bottlenecks, or formulating B2B CG advisory curricu | teach-hub |
| `teach-hub` | education | 2 | constructing interactive training paths for studio staff, mentoring trajectories, mission-based curricula, or  | cg-core-consulting |
| `investor-outreach` | startup | 3 | composing personalized investor pitches, grant applications | portfolio-summary |
| `negotiation` | business | 3 | preparing for any high-stakes dialogue: commercial negotiations, salary and offer talks, job interviews | career-radar |
| `ta-bu-plan` | startup | 3 | reviewing or expanding Ta-Bu animation startup strategy, challenging a proposed strategic direction | — |
| `story-dev` | narrative | 4 | developing dramaturgical animation narratives, character arcs, loglines, synopses, worldbuilding rules, step o | book-pipeline |
| `board-analyzer` | production | 5 | parsing and analyzing visual boards (Canvas, Miro, FigJam) to extract cards, connections, and structured task  | weeek-hub |
| `employee-hub` | production | 5 | evaluating artist competency scorecards, aggregating crew feedback, and auditing workload across studio depart | status-report |
| `ftrack-sync` | production | 5 | synchronizing project milestones, shot progress, asset statuses, and task assignments from Ftrack API for Mars | mattermost-sync, status-report |
| `houdini-bridge` | production | 5 | controlling a running Houdini 22.x instance through the fxhoudinimcp MCP bridge on loopback: scene builds, nod | cg-pipeline |
| `mattermost-sync` | production | 5 | synchronizing studio chat channels, compiling daily communication digests, and isolating cross-departmental bl | ftrack-sync, weeek-hub |
| `meetings-hub` | production | 5 | decomposing production meeting transcripts into prioritized action points with assignees and deadline mileston | — |
| `status-report` | production | 5 | compiling executive producer status reports for Mars and Kot animation features with department velocity and d | employee-hub, ftrack-sync |
| `weeek-hub` | production | 5 | synchronizing Weeek project workspaces, identifying overdue task blockers, or balancing sprint kanban boards | board-analyzer, ftrack-sync, mattermost-sync |
| `career-radar` | profile | 6 | executing weekly executive market intelligence scans, vacancy scoring, and career opportunity radar for the operator | goal-system, negotiation |
| `goal-system` | strategy | 6 | setting SMART annual, quarterly, or life milestone goals across career, health, creative, family, and wealth d | career-radar, negotiation |
| `health-hub` | health | 6 | analyzing laboratory blood biomarkers, ultrasound findings, clinical consultation notes, and preventive health | training-hub |
| `portfolio-summary` | finance | 6 | analyzing personal multi-currency financial balances, investment brokerage assets, and monthly cashflow dynami | investor-outreach, tax-compliance |
| `tax-compliance` | finance | 6 | calculating individual entrepreneur (IP) taxes, self-employed declarations, social fund payments, and accounti | portfolio-summary |
| `training-hub` | health | 6 | retrieving nocturnal HRV, sleep architecture, resting HR, and ACWR training load indices from telemetry_sync Connect,  | health-hub |
| `uc-diet-planning` | health | 6 | structuring medical nutrition protocols, gut-soothing weekly menus, and anti-inflammatory diets for chronic_condition | — |
| `agent-browser` | engineering | 7 | interacting with websites or Electron/desktop apps exposed via CDP beyond HTTP probing: navigating pages, fill | ui-inspector |
| `api-contract-generator` | engineering | 7 | generating strict JSON schema contracts, TypeScript interfaces, and inter-process communication specs between  | — |
| `cg-pipeline` | production | 7 | executing multi-DCC production pipeline steps: procedural modeling, scene assembly, USD overrides, master cutt | cut-suite |
| `comfy-studio` | ai | 7 | designing, compiling, or refactoring JSON node graphs for ComfyUI, or batch executing 3D neural passes, depth  | cg-pipeline |
| `cut-suite` | production | 7 | directing hybrid 2D/3D/AI animatics, planning camera keyframe layouts, cutting shot timelines, calculating fra | cg-pipeline, openmontage-builder |
| `higgsfield-seedance-prompt` | ai | 7 | engineering cinematic camera movement, lighting, and temporal coherence prompts for Higgsfield and Seedance vi | cut-suite, openmontage-builder |
| `openmontage-builder` | production | 7 | performing generative video assembly, timeline orchestration, reference-guided pacing cuts, and automated hard | cg-pipeline, cut-suite |
| `temporal-consistency-guard` | ai | 7 | verifying visual and narrative continuity, character wardrobe constancy, and lighting consistency across AI vi | — |
| `ui-inspector` | engineering | 7 | inspecting frontend web UI applications, probing HTTP ports for 200 OK liveness, verifying stylesheet assets,  | — |
| `ai-rule` | system | 8 | creating, testing, or updating canonical 5-part system rules in .opencode/rules.md per the Rule #41 Governance | — |
| `context-compressor` | system | 8 | compressing large multi-file directories and codebase contexts into minimal-token Markdown bundles per Rule #4 | — |
| `dev-flow` | system | 8 | planning multi-step software engineering cycles, designing test coverage matrices, managing git branches, or a | — |
| `document-hub` | system | 8 | converting, extracting text, OCR parsing, or restructuring PDFs, DOCX, and spreadsheet documents, or producing | — |
| `external-skills-gateway` | system | 8 | searching, inspecting, filtering, or integrating open-source agent skills from skills.sh, Vercel Labs, and Git | skill-creator |
| `file-lifecycle` | system | 8 | classifying and routing newly drafted notes, reports, and knowledge assets to their canonical Obsidian Vault f | — |
| `github-ops` | engineering | 8 | searching GitHub repositories, inspecting issues, analyzing pull requests | — |
| `llm-council` | meta | 8 | orchestrating multi-agent consensus debates, adversarial evaluations, multi-model synthesis on critical decisi | — |
| `obsidian-bases` | system | 8 | creating, validating, and maintaining Obsidian Bases | — |
| `obsidian-plugin-builder` | system | 8 | scaffolding, implementing, building, deploying, or debugging custom Obsidian plugins | — |
| `prompt-improver` | meta | 8 | adapting the operator's raw, handwritten, or voice-dictated prompts into precise structured agent tasks | skill-router |
| `reverse-engineer-anything` | engineering | 8 | reverse-engineering native, managed, Electron/JavaScript, packaged, firmware, SQLite, or browser targets, or d | system-architect |
| `skill-creator` | system | 8 | creating, validating, linting, updating, dieting, or routing-evaluating skills in AnD os. Enforces SKILL_MODUL | external-skills-gateway |
| `skill-router` | system | 8 | arbitrating between competing domain skills and routing complex multi-step user prompts to the single primary  | task-graph |
| `system-architect` | system | 8 | bootstrapping new software projects, web services, games, 3D pipelines, or core modules. Enforces Spec-Before- | reverse-engineer-anything |
| `system-audit` | system | 8 | running Health Grid integrity validations across the 5 rings, auditing the system's own quality gates | skill-creator |
| `task-graph` | system | 8 | planning complex multi-step or cross-domain tasks: decomposing into a dependency DAG | skill-router |
| `ios-game-builder` | gamedev | 9 | prototyping, engineering, compiling, and debugging native iOS/macOS games and apps in Swift, SwiftUI, and Spri | — |

---

## Registry Links

- [[and_os/lib/skills/CONTEXT|Full skills registry map]]
- [[and_os/lib/skills/README|Skill creation and lookup specification]]
- [[KNOWLEDGE|Global knowledge topology]]
- [[Nero/CONTEXT|Nero domain root atlas]]
