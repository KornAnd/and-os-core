# Risk Vocabulary (R1-R6 / T1-T6) — shared language for code-quality findings

> **Provenance:** adapted 13.12 from `hyhmrright/brooks-lint` (MIT License,
> v2.1.1 — the risk synthesis of twelve classic engineering books: Brooks,
> McConnell, Fowler, Martin, Hunt/Thomas, Evans, Ousterhout, Winters/Manshreck/
> Wright, Osherove, Whittaker/Arbon/Carol, Feathers, Meszaros). Ingest path:
> external-skills-gateway (knowledge reference, reuse-over-create). The
> vocabulary is the synthesis of brooks-lint; the MAPPING column is AnD os
> system evidence (which existing check/tool covers each risk).

## Why a vocabulary

Findings without a shared risk language degenerate into opinion fights. Each
risk class below has: a NAME (for findings), a DEFINITION, and a MAPPING to
the system's existing checks — so a finding is classified, not debated.
K7 discipline applies: a risk is REPORTED only with evidence; an unassessed
dimension stays "unassessed", never silently clean.

## Production-code risks (R)

| ID | Risk | Definition | System mapping (evidence) |
|----|------|-----------|---------------------------|
| R1 | Cognitive Overload | a reader must hold too many concepts/branches to follow the change | review judgement; arch_probe `shallow-module` (interface/implementation ratio) is the mechanical proxy |
| R2 | Change Propagation | one change forces edits across many modules (coupling) | arch_probe `import-cycle` (Tarjan SCC) + `wide-directory` |
| R3 | Knowledge Duplication | the same knowledge lives in several places (divergence risk) | clean_code_probe partial (duplicate-site detection is review-level); the code-work goal-registry centralizes per-script intent |
| R4 | Accidental Complexity | complexity from the implementation, not the domain | clean_code_probe nesting gate (>4) + silent-except gate |
| R5 | Dependency Disorder | dependencies flow the wrong way / external deps unvetted | arch_probe import graph (inward rule); external deps = the gateway vet (security S1-S9 + content-citation) |
| R6 | Domain Model Distortion | the code's structure misrepresents the domain (leaky abstractions, anemic models) | review-level (judgement); the code-work goal-axis (spec conformance) is the systematic proxy |

## Test risks (T)

| ID | Risk | Definition | System mapping (evidence) |
|----|------|-----------|---------------------------|
| T1 | Test Obscurity | a failing test does not reveal what broke | TEST_AUDIT 4-question bar (what defect does it catch) |
| T2 | Test Brittleness | tests fail on unrelated change (flaky, over-mocked) | flaky-tracking; GATE_INTEGRITY (weakened gates) |
| T3 | Test Duplication | the same assertion lives in many tests (maintenance tax) | TEST_AUDIT (cost question) |
| T4 | Mock Abuse | tests assert against mocks, not behaviour | TEST_AUDIT (behaviour-vs-implementation) |
| T5 | Coverage Illusion | coverage % looks green while defects survive | **mutation-check** — invert a condition, run the suite, a GREEN mutant = a finding (the code-work `grade --mutation` mode is the systematic form) |
| T6 | Architecture Mismatch | the test suite's structure contradicts the code's architecture | arch_probe + suite layout review |

## Usage rules

1. A finding cites the risk ID + the evidence (file:line / measurement) — never the ID alone.
2. "Unassessed" ≠ "clean": a dimension without evidence is reported as unassessed (K7).
3. The mapping column is the system's CURRENT evidence base; when a check is
   added/removed, the mapping is updated in the same change (two-source discipline).
4. The vocabulary enriches language — it never replaces evidence-based judgement.
