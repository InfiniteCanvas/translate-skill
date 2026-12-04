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

## D1 = Dn — implementation, gate, dynamic audit

**Implementation.** Three agents, each in the checkout:
- core implementer: code, templates, `.history.json`;
- test author: `test_patch_targets.py` (unit), `test_patch_flow.py` (integration), and dashboard, report and config-coerce cases;
- doc author: the §6 mirrors and the rationale moved out of `pipeline.py` comments.

The `v021` migration was deleted after the maintainer reversed D1, before the gate ran.

**Isolation.** `check_isolation.py --verify` returned exit 0 at both boundaries: "main tree uncontaminated (HEAD 3eefb17a5da9)".

**Gate.** `PYTHONIOENCODING=utf-8 uv run F:/Research/translate-skill-wt-patching/tests/run_all.py`, run 3 times:

| Run | Exit | Result |
|---|---|---|
| 1 | 0 | 71 passed, 0 failed (71 script(s), 3497 check(s)) |
| 2 | 0 | 71 passed, 0 failed (71 script(s), 3497 check(s)) |
| 3 | 0 | 71 passed, 0 failed (71 script(s), 3497 check(s)) |

The diff-scoped tokenize comment check found 0 prose comments across 11 files. Committed as `b0bd922`.

**Audit lenses:** goal-conformance, correctness/state-machine, conventions/doc-mirrors, prompts/model-behaviour. The goal lens ran a differential against `3eefb17` using a deterministic fake. Five of six ineligible scenarios came out byte-identical; the exception is the issues-only feedback, which F13 intended.

| ID | Sev | Finding | Lenses | Evidence | Disposition |
|---|---|---|---|---|---|
| A1 | high | The splice truncates the FAITH reasons before re-verification, so a VALIDATE failure or a FAITH exception after a patch sends the full retry without the diagnosis | goal, correctness | reproduced (validate_loss.py, repro1 lead_a) | fix F1 |
| A2 | high | The FAITH output contract ("SUCCESS carries at most minor issues", with a single wrong pronoun counted as major) shifts verdicts for every chapter. The error was in the amended plan §3.1 | prompts; orchestrator confirmed by reading the template | template text | fix F2 |
| A3 | medium | PATCH `max_tokens` of 8192, against TRANSLATE's wire cap, breaks the AGENTS.md "do not trim max_tokens" rule; reasoning candidates truncate | conventions, prompts | rendered prompts: 8192 vs 256000 | fix F3 |
| A4 | medium | The stated bound omits the per-round BALANCE cleanup and glossary investigation calls | conventions, goal, correctness | reproduced (bound_extra.py, repro4): cleanup 9 / verify 9 vs 3 / 3 | document and test the full bound (doc round), plus F8 |
| A5 | medium | A patch can supply the final decline of the whipsaw pattern, causing a false needs-review | correctness | reproduced (repro2b) | fix F4 |
| A6 | medium | A custom `faithfulness.md` gets `issues` forced by strict schemas, gets numbered arrays, and becomes patchable | prompts, goal | predicted | fix F5 (gate on template capability) |
| A7 | medium | Line-spanning `alignment` defects cannot be fixed by patching one line | prompts | probe | fix F6a + template |
| A8 | medium | An unknown severity silently drops a target | prompts | probe | fix F6b |
| A9 | medium | A 5000-digit citation crashes the chapter | correctness | reproduced (repro3 R4) | fix F6e/f |
| A10 | medium | The window counts blank lines, giving about one real neighbour per side | prompts | rendered patch prompt | fix F7 |
| A11 | medium | Stale docs: `{i,t}` "FAITH only" (TRANSLATE uses it too), and `pipeline-diagram.html` shows 8 stages | conventions | quoted | doc round |
| A12 | low | `exhausted` is mislabelled and the whipsaw-in-patch stop logs no escalation, inflating the hit-rate (67% on a chapter no patch saved) | goal, correctness | reproduced | fix F8 (`patch_resolved`, new reasons, R/(R+E)) |
| A13 | low | Draft files are written after the splice save | correctness | reproduced (lead_c) | fix F9 |
| A14 | low | `patch_attempts` is unsanitized, stale jobs survive a TRANSLATE reset, and a pending job ignores a disabled config | correctness, goal | reproduced (R6, R7) | fix F10 |
| A15 | low | A newline in a patched `t` passes | prompts | predicted | fix F11 |
| A16 | low | A failed PATCH candidate is logged as "the run stops" | prompts | code read | fix F12 |
| A17 | low | Two per-test docstrings were rewritten rather than removed; stale `v021` pyc left behind | conventions, goal | quoted | fix F13 |
| A18 | low | The range rule is looser in the docs than in the code; range phrasing "to/through" is missed | conventions, prompts | probe | fix F6e |
| A19 | low | Cost wording overstates how small the PATCH prompt is | conventions | quoted | doc round |
| A20 | low | The FAITH prompt grows by roughly 9 tokens per blank line | prompts | estimate | document |
| — | low | Lead (d), feedback synthesized from issues when reasons are empty | correctness, goal | reproduced, benign | declared exception to §0.2 (plan amended) |
| — | low | A broken project-local patch template aborts the chapter | correctness | predicted | **no change**: matches the codebase's fail-fast template policy |
| — | low | `findings.speech_structure` never detects 「」 speech | prompts | probe | **deferred**: outside scope (`findings.py`) |
| — | low | With `--no-verify`, patching proceeds without an over-binding check | goal | code read | **no change**: the operator disabled verification, so documented behaviour |

Fix round 1 was dispatched with items F1–F13.

### Fix round 1 (F1–F13), delta re-audit, fix round 2

**Fix round 1.**
- Code, templates and tests: one fixer, re-running each auditor repro before and after.
- Docs: one doc pass.
- `check_isolation --verify`: exit 0. Comment check: 0.

**Gate, 3 runs:** exit 0 each time, "71 passed, 0 failed (71 script(s), 3583 check(s))". Committed as `e814373`.

**Delta re-audit of round 1.** Two lenses, both re-running every repro live.
- Code lens: fixed A1, A3, A5–A10, A13, A15–A18; A12 and A14 fixed with residue.
- Legacy-template differential against `3eefb17`: byte-identical across 7 scenarios, prompt bytes and schema included.
- A2 was **not closed**. The severity text still said major defects "by themselves make the translation unfaithful".

New items from the delta re-audit, all fixed in round 2:

| Item | Severity |
|---|---|
| Doc said "the failure tail is the ONLY place" patch state is cleared | medium |
| `maintenance.md` still said every FAITH failure records declines | medium |
| Test docstring said whipsaw falls back to a full retry | medium |
| Range citations crossing blank lines could never anchor | low |
| A lowered budget on resume still ran the pending job | low |
| `whipsaw` console line said "full retranslation" | low |
| A disabled config after a splice was labelled `untargetable` | low |
| A run of blank lines made the window unbounded, and the weakened 1o assertion went with it | low |
| `"issues"` marker false positive | low |
| `{i,t}` statement was unqualified | low |
| "Two calls" should read "two call kinds" | low |
| `[FAIL] consensus` line on the non-fatal patch path was undocumented | low |

**Fix round 2** (orchestrator, inline):
- `faithfulness.md`: "critical/major mark the defects the retranslation must fix".
- `.history.json`: three branch-only intermediate hashes removed. The net diff against `3eefb17` is append-only: one hash per edited template and one key per new template.
- Citation check:
  - cited lines must lie in 1..N;
  - at least one cited line must be non-empty;
  - every non-empty cited line must carry an issue;
  - an empty cited line is allowed only strictly between cited non-empty lines.
- Windows: each side is capped at 3×w raw lines, so a target spans at most 6w+1 lines.
- Resume: a pending job past a lowered budget is dropped as `disabled`, and the failure tail labels it `disabled`.
- The `whipsaw` console line now ends "- chapter stops for review".
- The legacy marker is now `"issues": [`.
- Docstrings and doc mirrors updated.

**Delta re-audit of round 2.** No high findings, and no path emits zero or two escalations.
- Tests 10p, 11h, 11i, 11j and flow 11h, 13h, 13i, 14a fail on `e814373`, so they prove the fixes.
- Its findings were stale mirrors and docstrings, plus a selector relaxation: a reason led by a blank line could anchor, reproduced.
- All three fixed. New tests 10s, 10t and 10u: 10t and 10u fail on `e814373`; 10s guards against the relaxation returning.
- Accepted as documented low:
  - a lowered `patch_max_lines`/`patch_max_fraction` does not shrink an already-pending job's targets, though the call bound holds;
  - the lowered-budget label is `disabled` on resume but `exhausted` in the tail;
  - a reformatted output example (`"issues":[`) degrades safely to legacy.

**Final gate (after fix round 2, 3 runs):** exit 0 each time, "71 passed, 0 failed (71 script(s), 3598 check(s))". Comment check: 0. `check_isolation --verify`: exit 0.
