# Codex repository instructions

## Before coding
Read `docs/MVP.md`, `docs/EXISTING_SYSTEM_INTEGRATION.md`,
`docs/ARCHITECTURE.md`, `docs/CONTRACTS.md`, governing `docs/specs/*`, and
`docs/TEST_STRATEGY.md`. This repository may already have working UI, chat, and memory.
**First discover the actual implementation; do not replace it.**

Use the implementation in src/portfolio as the runtime source of truth.
Read docs/README.md for the document map and
docs/design/IMPLEMENTATION_STAGES.md for current capability gaps.
Never assert that a source field or API exists until inspected; do not copy
secrets or production data into documentation or tests.

## Priority
1. Explicit current user request and governing product specs.
2. Typed contracts and acceptance scenarios.
3. Existing user-visible behavior that is not contradicted by specs.
4. Reference screenshots describe intended interactions; methodology is defined here.

## Non-negotiable architecture
- No LangChain or LangGraph. Plain Python orchestration and small ports/adapters.
- Preserve existing UI, chat routes, session IDs, follow-up memory, saved artifacts,
  auth and component styling unless a spec explicitly changes them.
- No parallel second chat application; extend the current one through adapters.
- LLM proposes typed plans; it never calculates metrics, arbitrary SQL, financial
  results, multiple-testing statistics, maturity, or alerts.
- Static UI and chat use the same analysis engine.
- Metrics, segments, snapshots and plans are versioned; analytics reproducible.
- Segment scanning controls candidate count, min sample, statistical reliability
  and multiplicity; a discovered pattern is not causal evidence.
- A 'third consecutive monthly deterioration' means three deteriorating transitions
  and thus at least FOUR comparable measurement points.
- Early-warning indicators are observed at the SAME MOB; unavailable mature NPL
  is never filled in with a prediction that is labelled observed.
- Partner Profit/NPV/EL are optional and must return explicit UNAVAILABLE if
  required inputs/methodologies are missing; risk/volume analysis still works.
- Monitoring evaluates on new snapshot events without LLM, pins definitions,
  enforces maturity and the pinned policy minimum, and deduplicates redeliveries.
  Small POS-partner controls may use a separate explicit minimum; distinguish
  business-rule criticality from statistical confidence.
- No per-turn semantic-memory extraction. Keep current memory implementation and
  add missing functionality only when a concrete gap is established.
- Mem0/Mirix are optional adapters, not required dependencies or systems of record.

## Coding workflow
1. Write a current plan in `docs/exec-plans/<task>.md` for non-trivial work;
   consolidate resolved requirements into governing docs and remove obsolete plans.
2. Capture baseline UI/chat/memory behavior as adapter-backed regression tests.
3. Add failing tests for the requested MVP feature.
4. Implement a small vertical slice inside existing code boundaries.
5. Run `make test-fast` and `make test-presentation`.
6. Report changed files, before/after behavior, test results and assumptions.

Presentation golden scenarios must not be changed merely to make failing code pass.
Offline tests use a real deterministic fixture, not responses copied from YAML expected values.
If the offline runner is missing, `test-presentation` **must fail**.

## Agent skills

### Issue tracker

For publishing or reading tasks and specs, use the local Markdown tracker. See `docs/agents/issue-tracker.md`.

### Triage labels

For assigning task status, use the standard labels in `docs/agents/triage-labels.md`.

### Domain docs

Before exploring domain behavior, follow the single-context layout in `docs/agents/domain.md`.
