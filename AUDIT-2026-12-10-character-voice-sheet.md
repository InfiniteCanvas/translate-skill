# AUDIT: Contextual Character & Voice Sheet (1B)

Plan: `plan_contextual_character_voice_sheet_1b.md` (§0 is the pinned goal; §7–§12 the orchestrator's amendment).
Campaign: 2026-12-10. Worktree `D:/Repos/vibed/translate-skill-wt-characters`, branch `scratch/character-voice-sheet`, base `69caa91`.
Gate: `$env:TEMP='D:\Temp\nt-gate'; $env:TMP='D:\Temp\nt-gate'; $env:PYTHONIOENCODING='utf-8'; uv run <checkout>/tests/run_all.py`

## Pinned functional goal (verbatim)

> A translation project keeps a project-owned `characters.json` holding long-range
> character identity — canonical source name, source-language aliases, canonical
> English name, pronouns, a short voice note, and how that character addresses each
> other character. Every chapter injects a `[Character Voices]` block, listing only
> the characters that actually appear in that chapter's source, into the TRANSLATE,
> PATCH and FAITH prompts; and after the chapter is accepted, one extraction call
> proposes additions and material updates, which are merged into `characters.json`
> without ever overwriting a concurrent manual edit to an entry the stage did not
> touch. The feature is advisory: it never fails a chapter, and a project that turns
> it off behaves exactly as it did before it existed.

## P1 — static audit (exactly one round)

Six lenses dispatched on `minimax/MiniMax-M3` (effort on), read-only, no gate runs. **All six landed and were merged once**, as the workflow requires: goal-testability (12 findings), goal-achievement (11), data-safety-and-migration (9), prompt-and-model-behaviour (10), convention-poisons (8), feasibility (5). 55 raw findings → 27 deduplicated → 5 confirmed-by-convergence clusters, 2 refuted, 1 accepted limitation, the rest precision/wording. The plan was amended in one pass (347 → 415 lines); §1–§6's original body is untouched.

### Merge outcome — structural dispositions (all applied to the plan)

| # | Disposition | Where | Lenses |
|---|---|---|---|
| D1 | `snapshot` stores COPIES; `apply_updates` REPLACES dicts and never touches an unnamed entry; stamp only a changed entry; `save_diff` takes `modified` explicitly | §0.3, §0.4, §8.6 | 4 |
| D2 | Concurrent manual edit WINS even over an entry the stage touched, one `[warn]`; `changed` guard; mid-flight deletion writes nothing | §0.4, §8.6 | 3 |
| D3 | `read` sanitizes per-entry types; `contextual` filters non-str — the per-attempt call at `pipeline.py:2258` is outside every try/except | §0.5, §8.1, §8.6 | 1 + orchestrator verification |
| D4 | Error guard is `except client.LLMFatal: raise`, NOT `except PipelineError: raise`; goal prose narrowed | §0 prose, §0.5, §8.4, §12.1 | 3 |
| D5 | `faithfulness.md` NOT edited; one non-verdict-bearing guidance line inside the rendered block | §8.3, §8.7, §12.1 | 4 |
| D6 | v021 DELETES the inherited key; `test_migrate.py` 1i/1j2 updated to exempt `characters` | §8.2, §8.8, §10, §12.1 | 3 |
| D7 | `cmd_init` `existing_state` predicate learns the sheet; `(every job)` console line corrected | §0.9, §8.2, §9, §10 | 2 |
| D8 | Delegated matcher called UNCAPPED; adapted view carries FULL entry dicts | §0.1, §8.3, §8.6 | 3 |
| D9 | Stage owns every console line; `save_diff` returns reasons and prints nothing; `stage_exit` always runs | §8.4, §8.6 | 3 |
| D10 | `name` optional in schema; pinned only on an exact glossary `source` match with non-blank `translation` | §0.3, §8.5, §8.6 | 2 |
| D11 | `consensus_characters.md` carries EXACTLY `{{task_prompt}}` + `{{candidates_section}}` and an explicit `{"updates": [...]}` output instruction | §8.5 | 1 |
| D12 | Prompt-sniffing fakes route on `job` FIRST — the injected block carries model-authored text | §8.5, §10 | 1 |
| D13 | `max_character_updates` (15) caps applied rows; `known_characters` is the same SET but ~1.4x the rendering | §0.3, §8.5, §8.8 | 1 |
| D14 | Doc mirrors: SKILL.md:662-664 inheritance sentence, EXAMPLES.md:483-485, init console line; counts become RULES per the maintainer's v2-overlay decision | §11 | 2 |
| D15 | v021 DESCRIPTION names every effect; `.history.json` APPENDS revisions | §8.8 | 1 |
| D16 | Precision: `min(k, cap)`; resume + fan-out carve-outs; re-init raises; non-blank after strip; block-list normalization before comparing; multi-part integration case; docstring rule governs NEW files only; characters' defaults equal glossary's key-for-key | §0, §8.2, §10 | several |

### Refuted (evidence recorded, not applied)

- **"v021's strip is dead code"** (goal-achievement) — `materialize_config` uses the CURRENT `PROVIDER_JOBS` and seven earlier steps call it, so a one-pass version-0 walk writes the key; v016 keeps the block. Plan §7.1.
- **"recap.md must change"** (goal-achievement) — editing it would itself break condition 6, and §5 names two templates. Plan §7.1.
- **Accepted limitation, not a defect:** aliases union forever with no retirement command (§1 non-goals). Hand-editing is the correction path and D2 makes that edit permanent.

### Delta re-audit

The dispositions above are structural (error semantics, a dropped template edit, a changed repo invariant), so the workflow requires a **delta-only** re-audit of what changed — never a second full round.

**Delta round result** (`vt-auditor`, `minimax/MiniMax-M3`, effort on): 6 findings — 1 high, 3 medium, 2 low. All six applied to the plan; the auditor cleared D1's precedence, D3's TypeError closure, D4's catch sufficiency, D5's byte-identity, D6's decidability, D10 and D13's cap interaction, and swept every other provider-key assertion in the suite as raw-vs-resolved.

| # | Finding | Disposition applied |
|---|---|---|
| Δ1 (high) | The D6 sweep missed a THIRD raw-disk full-chain assertion: `test_migrate.py:1001-1004` (check 9l, the v6 fixture) has the identical `sorted(disk["providers"]) == sorted(PROVIDER_JOBS)`. Verified directly. | §8.2 + §10 now exempt **three** checks (1i, 1j2, 9l). `9b` at :937 is a direct v007 call — v021 never runs there — so it needs no change. |
| Δ2 (med) | The characters call names no arbitration, so `consensus._log_fatal` emits a terminal `fatal` event and a `[FAIL]` line saying "the run stops" — which the new guard then absorbs, leaving the run's own record claiming a stop that never happened. The "caller's to judge" precedent covers only arbitration-named calls. | The call now passes `arbitration="characters"`. Verified at `consensus.py:109` (`consensus_{arbitration or job}.md`) that the SAME template merges and the arbitrator block is still the job's; `_log_fatal` (`:206-210`) then emits `{"fatal": false, "arbitration": ...}`. This is the repo's own sanctioned mechanism, not a workaround. |
| Δ3 (med) | `save_diff`'s "re-read the file" was undecided between raw and sanitizing, and the two horns are opposite: raw-vs-sanitized comparison mistakes coercion for a manual edit; a sanitizing re-read deletes the user's malformed entries on the next write. | `read` **DROPS, never COERCES** — a kept entry is a verbatim copy of the disk entry, malformed optional fields are left as read and ignored by matcher/renderers. `save_diff` re-reads **RAW**, so dropped entries survive on disk and the disk-wins comparison is verbatim-comparable. |
| Δ4 (med) | The guidance line named "task 1", which is a pronoun/register check only in `faithfulness.md`; `translation.md`'s item 1 is "Structure Preservation" and `translation_patch.md`'s is "Scope". | The line is now **prompt-agnostic** — no task number, no verdict rule — and obeys the same token ban as the extraction template, since it is shipped text entering all three prompts. |
| Δ5 (low) | The token ban covered only the extraction template, and `mock_server.py` has no job concept so it cannot route on `job`. | Ban extended to the guidance line; `mock_server.py` documented as the manual review-e2e kit whose balanced-array fallback degrades to the advisory warn path. |
| Δ6 (low) | Rows beyond `max_character_updates` were dropped with no record. | A capped-out row now contributes a skip reason naming the cap, like any other skipped row. |

**Static phase closed.** One full round + one delta round, as the workflow prescribes. No further static audit; the next evidence is executable.

### Confirmed by convergence (≥2 lenses) and re-verified by the orchestrator against the code

**C1 — the concurrent-edit guarantee rests on an unstated invariant (high).** goal-testability + data-safety. §0.3 says `last_updated_chapter` "stamped" with no scope; §8.6's `save_diff` decides what to write by VALUE-DIFF and discards the `modified` set `apply_updates` already returns. Verified: `pipeline._glossary_terms_snapshot` (`pipeline.py:1757-1763`) stores **references** to the live entry dicts, and `_save_glossary_changes` (`:1789`) compares `before.get(source) == term`. The glossary is safe only because `glossary.upsert` **replaces** the dict (`glossary.py:479`, `terms[i] = norm` after `norm = dict(entry)`). So an in-place `apply_updates` makes every diff empty → the stage reports `[ok] characters: N updated` and persists **nothing**; an `apply_updates` that normalizes untouched entries makes every diff non-empty → every entry is carried → a concurrent manual edit is silently reverted. Both failure modes are real and opposite.
  Disposition (proposed): `snapshot` stores **copies**; `apply_updates` **replaces** entry dicts and never touches an entry no proposal names; `last_updated_chapter` is stamped **only** on a merged entry; `save_diff` takes `modified` explicitly and writes exactly that set.

**C2 — a malformed per-entry sheet can fail every chapter (high).** data-safety. Verified: `glossary.contextual` builds `sorted(owners, key=lambda s: (-len(s), s))` (`glossary.py:554`), so a `"source": 123` raises `TypeError`; and the per-attempt call at `pipeline.py:2258` sits at the top of the `while True:` attempt loop **outside every try/except**, before `failed_stage` is even assigned. The exception escapes `run_chapter` and the chapter is marked needs-review — for every chapter, since the sheet is read once per chapter. Contradicts condition 5.
  Disposition (proposed): `characters.read` sanitizes per-entry field types and reports a reason naming the dropped entries; `characters.contextual` additionally filters non-str matchables before delegating.

**C3 — `except PipelineError: raise` vs "never fails a chapter" (high/medium).** goal-achievement + goal-testability. Verified: `errors.py` states the invariant outright — `PipelineError` means "this is fatal, do not absorb me" — and `LLMFatal`/`LLMExhausted` inherit it deliberately so all six stage guards pass it through; `tests/test_fatal_provider_errors.py` pins that routing. Absorbing it would break a documented, tested invariant.
  Disposition (proposed): keep the re-raise; narrow the goal prose to "never fails a chapter on account of its own data or the model's response". Since `characters` inherits the glossary job's blocks, a provider-fatal condition would already abort GLOSSARY_EXPAND — the feature adds no new failure mode.

**C4 — the delegated matcher truncates before the mandated ranking (medium/low).** goal-testability + goal-achievement. Verified: `glossary.contextual` sorts `(-count, source)` and returns `pairs[:cap]` (`glossary.py:570-571`). Disposition (proposed): the delegation is **uncapped** (cap = population size), then rank `(-count, -recency, source)` and slice.

**C5 — v021's strip: deletion is required, and it breaks two existing checks (high).** goal-achievement called the strip dead code; data-safety called the deletion reading test-breaking. **The orchestrator refutes the first and confirms the second.**
  - Not dead code: `common.materialize_config` folds `config.load_config` with the **current** `PROVIDER_JOBS`, and v001/v002/v003/v004/v007/v008/v011 all call it. A version-0 project walking the whole chain in one pass therefore gets `providers.characters` written by those earlier steps. `v016._strip_providers` removes default-valued **keys** and the retired endpoint but keeps the block, so a normalized `{base_url, model}` survives it — authored, and frozen against later `providers.glossary` edits. The strip is needed exactly as §8.2 describes.
  - But deletion breaks the suite: `tests/test_migrate.py:253-255` (1i) asserts `sorted(disk["providers"]) == sorted(config.PROVIDER_JOBS)` on the RAW disk after the full chain walk, and `:256-262` (1j2) asserts every job is list-shaped. Deleting `providers.characters` fails both.
  Disposition (proposed): v021 **deletes** the key (only deletion restores the inheritance its rationale depends on), and 1i/1j2 are updated in P2 to exempt the inheriting `characters` job, with the reason carried in the check name. Recorded as a deliberate invariant change in §12.

### Singles awaiting the merge

- **faithfulness.md edit makes the sheet verdict-bearing** (goal-achievement, high). The template says twice that "tasks 1-4 alone decide the verdict" and that severity never constrains it; adding task 5 makes a model-written sheet entry able to fail chapters. It also falsifies condition 6's byte-identity-when-off, which no shipped-template edit can satisfy (`fill()` has no conditionals — verified at `pipeline.py:274-302`). Proposed: **do not edit faithfulness.md**; carry one non-verdict-bearing guidance line inside the rendered `[Character Voices]` block, which already reaches FAITH via `{{background_section}}`. Note the shipped `"major"` definition already covers "a wrong pronoun or speaker, or a register break on a specific line", so §5.2.4's severity is already delivered; only the pointer to the block is new. This deviates from §5.2.4's named file and is flagged to the user.
- **`cmd_init`'s `existing_state` predicate must learn characters.json** (data-safety, medium). Verified at `translate.py:394-398`: it lists only glossary/tn_history/story_state, so a project holding only characters.json falls into the RESET branch and the sheet is destroyed without `--force`. The three literal console strings pinned by `test_init_reset.py:68-72` change with it.
- **Unreadable-file console contract undecided** (data-safety medium + goal-testability low). `save_diff` has no tag parameter; an early `return` inside the try skips `stage_exit` and leaves an unmatched begin event; two components can each print a warn. Proposed: the stage owns every console line, `save_diff` returns reasons instead of printing, and the unreadable-at-entry path prints one tagged warn, skips `save_diff`, and still runs `stage_exit`.
- **`save_diff` has no `changed` guard** (data-safety, low). Verified the mirror has one (`pipeline.py:1786`, `:1799-1800`); without it the file is rewritten every chapter, moving mtime and producing content-free project commits.
- **`name` pinned through a variant match** (goal-testability, medium). `glossary.find` (`glossary.py:82-86`) matches variants too. Proposed: pin only on an exact `source` match with a non-empty `translation`.
- **Condition 1 "exactly those k" vs the cap; condition 3's resume carve-out and fan-out call count; condition 9's re-init raises rather than preserves; whitespace-only `source`; exactly-equal shape normalization; the integration suite's missing multi-part case; the SKILL.md cost formula when characters' width follows glossary** — all wording/precision, dispositions drafted, applied at the merge.
- **recap.md left untouched** (goal-achievement, medium) — proposed REFUTE: editing recap.md would itself break condition 6's byte-identity-when-off, and §5 names only two templates. **Aliases never retired** (low) — accepted as a recorded limitation; §12 adds no maintenance command.

### Cleared by the lenses (negative results worth keeping)

`project.atomic_write_text(path, text, newline=None)` exists with the assumed signature; the BOM / `ensure_ascii=False` / indent / trailing-newline claims match `glossary.save` and `story.save_state`. The migration chain is registry-free with v020 as head, so v021 is correct. v021 must not materialize the two DEFAULTS keys (`test_migrate.py:242-245`). All three target templates really carry `{{background_section}}`, and `build_ctx`'s default keeps the block out of GLOSSARY_EXPAND/TN_GENERATE. P1 is inert (no test calls `project.paths()`), so P1 and P2 can each land green. No other project-file enumerator needs to learn characters.json. The plan's test citations are accurate.

## P2 — bootstrap

- `git worktree add D:/Repos/vibed/translate-skill-wt-characters -b scratch/character-voice-sheet` → HEAD `69caa91bdc52`, identical to main's tip.
- Isolation baseline: `python workflows/check_isolation.py --record --repo D:/Repos/vibed/translate-skill` → `[ok] recorded isolation baseline`, `HEAD 69caa91bdc52`, `source clean`. `--verify` at bootstrap and again after the baseline gate: `[ok] main tree uncontaminated (HEAD 69caa91bdc52, source 0 pre-existing)`, exit 0.
- Machine-local state: `novel-translator/config.local.json` does not exist on this machine (`Test-Path` → False), so there is no layer-1 overlay to copy into the checkout. The phases that touch provider resolution are therefore exercised with no overlay — which is also how `tests/run_all.py` runs (`ambient_overlay_hidden()`).
- Vacuous-green probe, from `D:\Temp` (an unrelated cwd), in the gate environment:
  - `uv run <checkout>/tests/test_template_assets.py` → `30 passed, 0 failed`, exit 0.
  - `uv run <checkout>/tests/test_does_not_exist.py` → `error: Failed to spawn ... (os error 2)`, exit 2. The gate fails loudly on a missing path.

## Baseline gate on main (before any change)

- **Run 1** (default environment, `PYTHONIOENCODING=utf-8` only): exit 1 — `69 passed, 2 failed (71 script(s), 3576 check(s))`.
  - `test_fix_guard.py`: `10e`/`10f` — the expected skip line is unquoted (`--project {other_flag}`); the actual line quotes the token (`'--project=C:/PROGRA~3/Temp/...'`).
  - `test_parser_project.py`: 20 checks — `resolved=R:\Temp\nt-parser-project` against a fixture built from `C:\PROGRA~3\Temp`.
  - Cause, verified rather than inferred: `TEMP`/`TMP` are `C:\PROGRA~3\Temp`, which `Get-Item` reports as `C:\ProgramData\Temp` with `LinkType=Junction`, `Target=R:\Temp`. `Path.resolve()` therefore returns a different path than the fixture, and `shlex.quote` quotes a token containing `~`. Both failures are this machine's temp-directory shape, not a defect in the skill — the same class of environment fix the 1A ledger recorded for the cp1252 console.
- **Run 2** (gate environment: `TEMP`/`TMP` = `D:\Temp\nt-gate`, a plain directory): exit 0 — `71 passed, 0 failed (71 script(s), 3598 check(s))`. Both run-1 failures disappear and the check count rises by 22 (the two failing suites now run every check), so the junction diagnosis is confirmed rather than a defect masked. **This is the baseline every phase gate is measured against.**
- **Run 3** (same environment, cwd = the checkout, branch point `822092b`): exit 0 — `71 passed, 0 failed (71 script(s), 3598 check(s))`, byte-identical totals to run 2. The gate is green **in the checkout**, which is where every phase gate runs, so a phase's red is attributable to that phase's diff and not to the environment or the branch point.

## D1 — P1 data layer

(pending)

## D2 — P2 job, init, migration, templates

(pending)

## D3 — P3 pipeline (whole-branch round)

(pending)
