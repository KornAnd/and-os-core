# AB_PROTOCOL.md — Quarterly Memory A/B Protocol (R1, guide-analysis 22.11)

**Purpose:** memory is effective only if it changes outcomes, not if it exists.
This protocol produces a physical evidence of the value of the Pre-flight
Recall loop (Rule #13) — or a red flag that the layer is theater.

**Source of the method:** claude-code-ultimate-guide v3.46.0, memory-systems.md
(«Use representative tasks to compare configurations, recording the model,
loaded files, and violations of each rule») + the MemUse preprint lesson
(memory layers sit within 0.4 p.p. of a no-memory baseline: most delivered
records are irrelevant, relevant ones go unused).

## Cadence
- Quarterly, or after any large memory/skill cycle (>30 new records, or a
  pipeline change in `continuous_learner` / `quick_find`).
- Never between two active production sprints (task quality must be comparable).

## Task selection (3 representative tasks)
Pick from the last quarter's telemetry journal (and_os/lib/skills/telemetry.md) —
real tasks, not synthetic ones. One per class:
1. **Code/technical** (a resolved problem in and_os/ or a domain toolchain)
2. **Production/operational** (Mars/Kot or studio process)
3. **Creative/knowledge** (story, article, or research)

Each task must have a known correct resolution (so "resolved" is verifiable).

## Design
For each task, TWO runs with the SAME prompt and the SAME model:
- **OFF** — Pre-flight Recall prohibited (agent must not call `sys_cli find`).
- **ON** — Pre-flight Recall mandatory (full Rule #13 loop before first action).

Order alternates per task (OFF,ON / ON,OFF / OFF,ON) to cancel drift.
Record the model name and version for every run.

## Metrics per run (physical, from the trace — not self-report)
| Field | Definition |
| --- | --- |
| `resolve` | 1 if the task completed without a user correction cycle; else 0 |
| `recall_hits` | number of records returned by `find` (0 for OFF runs) |
| `relevant` | number of returned records that were actually relevant (read the trace: which outputs were cited/used) |
| `used` | number of records that changed the produced work (diff/commit evidence) |
| `rework` | count of user correction cycles |
| `time_s` | wall time of the run |

## Verdict
- **EFFECTIVE:** `resolve(ON) >= resolve(OFF)` AND `used >= 1` in at least one
  task AND `relevant/recall_hits >= 0.3` on average.
- **THEATER (red flag):** `resolve(ON) == resolve(OFF)` with `used == 0` on all
  tasks, OR `relevant/recall_hits < 0.3` (retrieval noise drowns the signal).
  → Action: Mode 3 (Manage: prune/supersede) + a quick_find synonym/index fix
  before the next quarter. Re-run the A/B after the fix.
- Record the verdict + the metrics table in the quarterly SSoT report
  (Nero/reports/) and one telemetry line (`skill=memory`, notes = verdict).

## Honesty guard (anti-self-grading bias)
`relevant`/`used` are read from the physical trace (the find output blocks and
the produced artifacts), never from the agent's self-assessment. If a task's
trace cannot be read, mark that run `INVALID` and re-run it.

## Anti
- No synthetic benchmark tasks ("solving 3 math problems with memory") —
  representative real tasks only.
- No cherry-picking: all three tasks are reported even when the verdict is
  mixed (e.g. effective for code, theater for creative).
- No conclusion from a single task: the verdict is over the triple.
