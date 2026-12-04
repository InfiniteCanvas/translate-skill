# AUDIT: Targeted Line-Range Patching (1A)

Plan: `plan_targeted_line_range_patching_1a.md`. The pinned goal is §0 of the plan.

## P1 — static audit (one round)

**Lenses:** goal-testability, goal-achievement, feasibility, convention-poisons,
retry-machinery, prompt-model-behaviour, plus the orchestrator's scout findings.
After one merge step, 25 findings remained: 9 high, 14 medium, 2 low. 19 of them
converged across two or more lenses. There were no high-severity single-source
findings, so nothing needed independent confirmation.

| ID | Sev | Finding | Disposition |
|---|---|---|---|
| F1 | high | FAITH saw unnumbered arrays, so line anchors were guesses | Accepted (maintainer D3): numbered `{i,t}` FAITH context, §3.1 |
| F2 | high | `consensus_translator.md` disqualifies every patch-shaped candidate | Accepted (maintainer D2): `consensus_patch.md` and an arbitration override, §3.3/§4.5 |
| F3 | high | The patch-attempt reset made the "per-chapter" bound per-attempt, and no bound was stated | Accepted as option B (maintainer D4): per-attempt budget, reset only in the shared tail, bound stated in §0.4 |
| F4 | high | "Jump start_idx" was not implementable, and the persist order skipped VALIDATE on resume | Accepted: PATCH is a real stage, single-save splice sets stage VALIDATE, §4.3/§4.4 |
| F5 | high | Placement vs overbind/whipsaw was unspecified, and patch rounds fed `term_declines` | Accepted: fixed order, patch rounds replace the attempt's entry, §4.3 |
| F6 | high | A confirmed-but-unretired over-bind could still be patched | Accepted: any `contaminated_terms` disqualifies, §4.1.2 |
| F7 | high | An empty target set or an unchanged patch gave FAITH a free re-roll | Accepted: empty-line anchors disqualify, `unchanged` escalates, §4.1/§4.4 |
| F8 | high | "Unchanged for non-applicable chapters" was unmet and untested | Accepted: the global FAITH change is declared, decidable §0.2, one test per reason |
| F9 | high | `.history.json` appends are migration-grade | Hashes appended. Migration first ruled in (`v021`), then **reversed by the maintainer during D1**: the overlay chain carries keys and templates, so the change follows the recent no-migration precedent over AGENTS.md's letter. `v021.py` was deleted before the gate ran. |
| F10 | medium | Patch-call exceptions were unhandled | Accepted: `try`, re-raise `PipelineError`, otherwise escalate with `error` |
| F11 | medium | PATCH's stage identity was undefined | Accepted: real stage, `[init] PATCH` line, `round` field |
| F12 | medium | Dashboard hit-rate had no implementation path | Accepted: collect/render/report.json spec, §4.7 |
| F13 | medium | Stale feedback, and `reasons` could go empty | Accepted: `feedback_mark` truncation, fb synthesized from issues |
| F14 | medium | Non-existent placeholder; translation rules missing | Accepted: §3.4 |
| F15 | medium | Reviewer arbitrator dropped line-0 issues | Accepted: keep line 0 from any candidate, §3.2 |
| F16 | medium | Unanchored systemic reasons were ignored | Accepted: reason anchoring, §4.1.5 |
| F17 | medium | No absolute cap and no token sizing | Accepted: `patch_max_lines`, pack-cap check, sized `max_tokens` |
| F18 | medium | Schemas dropped `additionalProperties`; bool lines accepted | Accepted: §2.2/§2.3, bool guard |
| F19 | medium | E2E assertions too weak | Accepted: §0 success conditions |
| F20 | medium | Wrong test harness; unit and integration mixed | Accepted (maintainer D5): fakes, split files |
| F21 | medium | Zero-comment check unsatisfiable | Accepted (maintainer D5): scoped to the diff, and `pipeline.py` comments removed |
| F22 | medium | Doc-mirror list incomplete | Accepted: §6 checklist |
| F23 | medium | "Model-agnostic" was not decidable | Accepted: offline properties, Goal 4 |
| F24 | low | Wrong gate command | Accepted: §7 |
| F25 | low | Rejected text shown unlabeled | Accepted: `REJECTED` label, return unchanged on mismatch |

**Deferred (recorded, not in scope):** the prose comments in script files other
than `pipeline.py`.

## P2 — bootstrap

- Checkout `F:/Research/translate-skill-wt-patching`, branch
  `scratch/targeted-patching`, base `3eefb17`.
- Isolation baseline: `check_isolation.py --record`, exit 0, source clean.
- Vacuous-green probe, run from an unrelated cwd:
  - missing suite path: exit 2;
  - `test_template_assets.py`: 28 passed, exit 0.
- Baseline gate on `main`:
  - `uv run tests/run_all.py`: exit 1, 67/69. `test_glossary_context` and
    `test_speech_gate` crash with `UnicodeEncodeError: 'charmap'` (the cp1252
    console). This is environmental.
  - `PYTHONIOENCODING=utf-8 uv run tests/run_all.py`: exit 0, 69 passed, 0 failed,
    3123 checks. **This is the gate command for this campaign.**
