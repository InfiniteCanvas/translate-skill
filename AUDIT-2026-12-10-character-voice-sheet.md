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

**Implementer: the root session.** The pinned Flash implementer (`minimax/MiniMax-M3.1-Flash-Preview`) failed with `Token Plan usage limit reached ... (2056)` before writing anything; the advisor tool hit the same error earlier, while all seven `MiniMax-M3` audits succeeded, so the exhausted bucket is model-specific. The user was asked and chose "You implement directly in the checkout". **Recorded deviation from the workflow's model split:** implementation runs on the orchestrator's model; the adversarial audit stays independent on `MiniMax-M3` in a separate session, so the implementer/auditor independence the split exists to protect is preserved.

**Scope — exactly four files, all in the checkout:**
- `novel-translator/scripts/lib/characters.py` (new, the §8.6 API)
- `novel-translator/scripts/lib/project.py` (the `characters` path key, one line)
- `tests/test_characters.py` (new unit suite, 59 checks)
- `novel-translator/references/file-formats.md` (`## characters.json` section + layout row)

Nothing imports the module yet, so the phase is inert.

**Self-check before the gate.** First unit run: `57 passed, 2 failed`. One failure was a test-ordering mistake (comparing a codepoint-sorted list against a hand-written order). The other was a REAL defect the suite caught: a malformed string `aliases` field was iterated character-by-character, so `"aliases": "乙"` became the matchable `"乙"` and a longer string would become single-character alternatives matching everywhere — exactly the hazard the data-safety lens flagged. Fixed with an `_aliases()` helper that treats a non-list field as absent, applied at all three read sites. Second run: `59 passed, 0 failed`, exit 0.

**Gate (live, orchestrator-run):**
```
Set-Location D:\Repos\vibed\translate-skill-wt-characters
$env:TEMP='D:\Temp\nt-gate'; $env:TMP='D:\Temp\nt-gate'; $env:PYTHONIOENCODING='utf-8'
uv run D:\Repos\vibed\translate-skill-wt-characters\tests\run_all.py
```
Exit **0** — `72 passed, 0 failed (72 script(s), 3657 check(s))`. Against the baseline (`71 / 3598`) that is exactly +1 suite and +59 checks, i.e. the new suite and nothing else moved.

**Isolation:** `check_isolation.py --verify` exit 0 before the gate and exit 0 after — `[ok] main tree uncontaminated (HEAD 69caa91bdc52, source 0 pre-existing)`. `git status` in the checkout shows exactly the four files above.

**Dynamic audit — three lenses on `minimax/MiniMax-M3`** (goal-conformance, conventions, correctness-and-security), scope = the uncommitted diff, gate output supplied as live evidence. **Nine distinct defects, none caught by the green gate.** Several were confirmed by two lenses independently and demonstrated by executed probes, not asserted.

| # | Defect | Sev | Lenses | Fix |
|---|---|---|---|---|
| A1 | `apply_updates` built its index from the FILTERED list but indexed the RAW list — with a malformed entry first, the write landed on the malformed entry, the intended character was never touched, and `save_diff` then wrote nothing with no reason | med | 2 | index over the raw list |
| A2 | `save_diff` could not tell "new source" from "user deleted it mid-chapter" — it re-appended, silently undoing the deletion | med | 1 | `if source in before` → honour the deletion, name it |
| A3 | `read()` kept only `version`/`characters`, so a `read()`→`save()` round trip deleted every other top-level key | med | 1 | `data = dict(raw)`, replace only `characters` |
| A4 | the merge silently rewrote malformed optional fields (`aliases: "abc"` → `[]`), contradicting "drop, never coerce" | med | 2 | assign only when the stored field is well-formed or the proposal supplies a value |
| A5 | the `pronouns` default-fill made a verbatim re-emit of an entry LACKING that key a modification and a stamp — the suite's fixtures all had the key, so the branch was dead across 59 checks | med | 2 | branch removed; only NEW entries get the canonical shape |
| A6 | a stored newline rendered as a forged second `[Character Voices]` header and a fake bullet inside the prompt | med | 1 | `_oneline()` collapses every rendered value |
| A7 | `updates=5` raised `TypeError` out of a call site that sits outside every try/except | med | 1 | container type-check returns a reason |
| A8 | a padded source never matched chapter text and a padded proposal forked a second entry | med | 2 | `_key()` trims for matching/merge/lookup; the stored field is never rewritten, so the disk-wins comparison stays verbatim |
| A9 | check 4g ("the changed guard…") exited at `if not modified` and never reached `if changed:` — replacing the guard with `if modified:` kept all 59 green | med | 1 | rewritten with a non-empty `modified` and a byte assertion |

Lows closed: duplicate sources deduped at read; `contextual` total on a None cap/body; a `modified` source absent from the sheet now reported; doc gaps (`render_known`, the guidance text, the cap value 15, the `read`-vs-`load` rationale, trimmed-key and voice-cap semantics); rationale de-duplicated out of the module docstring into the mirror; the banned-token check narrowed to the shipped guidance line as the doc claims.

**Refuted / documented, not changed:** `read` vs `load` naming is a deliberate §7 decision (a bare `load` cannot distinguish missing from unreadable) — the reason is now in the mirror. Unicode normalization stays at `glossary.json` parity. A non-`CHAPTER_RE` stamp sorting as recency 0 is the specified rule, now documented.

**Delta re-audit of the fixes** (`vt-auditor`, `MiniMax-M3`): verified **eight of nine closed by execution**, and found one defect the fixes themselves introduced —

| # | Defect | Sev | Fix |
|---|---|---|---|
| ΔA | fix A8's dedupe kept the FIRST duplicate while `save_diff`'s disk index mapped to the LAST, so an update to a duplicated character was dropped and blamed on an edit that never happened | med | one `_first_index()` helper, first-wins in `apply_updates`, `disk_index`, `live` and `snapshot` |
| ΔB | three doc-precision gaps: "lossless round trip" vs "stay on disk"; the voice-cap parenthetical; "a well-formed value" vs the code's truthiness test | low | mirror corrected to the code's exact behaviour |
| ΔC | totality did not cover a non-dict sheet or a None cap (reachable path already safe) | low | guards added; every public entry point total |

The delta auditor also confirmed 4g and 6d now prove their claims (it ran 4g's falsifier), and hashed both trees before/after its probes: 271 files, SHA-256 `0b2741b5…d86a2` unchanged, no `__pycache__`.

**Final gate — three consecutive runs, per AGENTS.md's "one green run is not evidence of green":**
```
RUN 1: 72 passed, 0 failed (72 script(s), 3680 check(s))  GATE_EXIT_1=0
RUN 2: 72 passed, 0 failed (72 script(s), 3680 check(s))  GATE_EXIT_2=0
RUN 3: 72 passed, 0 failed (72 script(s), 3680 check(s))  GATE_EXIT_3=0
```
3680 = the 3598 baseline + the suite's 82 checks (59 → 76 → 82 across the two fix passes). An earlier pair of repeats was CANCELLED mid-run because further fixes landed and they would have tested a mix of old and new code.

**Isolation:** `--verify` exit 0 at every boundary — before the first gate, after it, before the fix gate, after it, and after the triple run. `git status` in the checkout shows exactly the four intended files throughout.

**D1 closed.** P1 is ready to commit; no migration is owed in this phase (§9 assigns v021 to P2, and P1 touches neither DEFAULTS nor assets/templates).

## D2 — P2 job, init, migration, templates

Three lenses dispatched on `minimax/MiniMax-M3` (effort on), read-only, auditing the EXECUTED P2 code against the pinned §0 goal: **goal-conformance**, **correctness-and-security**, **conventions-and-docs**. The latter two died mid-read on a transient `net::ERR_HTTP2_PING_FAILED` (transport, not quota) and were retried successfully; all three landed. Both correctness and goal lenses verified behaviour by LIVE PROBES in temp dirs (migration chain walk, config resolution, init matrix), not by reading the gate output.

**Gate evidence.** Pre-fix: THREE consecutive full runs `72 passed, 0 failed (72 script(s), 3698 check(s))`, exit 0 each (race guard). Post-fix changed suites: `test_init_reset` 28, `test_migrate` 261, `test_provider_arrays` 61, `test_verify` 111 — all exit 0 (+25 checks). Post-fix full gate ×2: `72 passed, 0 failed (72 script(s), 3723 check(s))`, exit 0 each. Isolation `--verify` at the commit boundary: `[ok] main tree uncontaminated (HEAD 69caa91bdc52, source 0 pre-existing)`, exit 0.

**Verified clean by execution (no defect):** v021 bare-dict/list normalization, block-order-sensitive equality, parent selection (glossary else translator), authored-differing blocks kept, dry-run writes nothing, idempotent second run, invalid/array/list-providers configs left byte-identical, sibling keys + unicode survive, rewritten config still loads; full v001→v021 chain walk drops `providers.characters`, creates the empty sheet, ships both templates, leaves no DEFAULTS-at-default on disk, re-resolves characters==glossary; `PROVIDER_DEFAULTS["characters"]==["glossary"]` key-for-key; characters immediately precedes consensus; inheritance crosses overlay layers (normalized on the MERGED providers); arbitrator chain consensus_characters→consensus_glossary→global (identity preserved); consensus single-block refusal, protocol check, base-url requirement all fire; init create/preserve/force-reset/re-init-guard matrix; `--api-base` authors every job except characters; both templates' placeholder sets exact, no banned routing token, final line `"updates"`; `.history.json` sha256 recomputed and matching, append-only.

### Findings and dispositions (11 distinct; 4 medium, 7 low; no high)

| # | Lens | Finding | Sev | Disposition |
|---|---|---|---|---|
| C1 | conventions | `config.py` `_normalize_providers` + `_require_consensus_when_fanning_out` docstrings still state the old translator-inheritance / name-all rule | med | FIXED — both name the characters→glossary exception and "every member THAT FANS OUT" |
| C2/F4 | conventions+correctness | `file-formats.md` + `EXAMPLES.md` fan-out refusal rule overbroad / self-contradictory | med | FIXED — restated as "that fans out"; characters follows glossary's width; redundant clause dropped |
| C3 | conventions | `test_init_reset.py` module docstring quotes the old marker + three-file set | med | FIXED — docstrings updated to four files; fixture/snapshot/cases now byte-verify `characters.json` (1j/2h/3i) |
| C4 | conventions | README Tuning list omits the three new DEFAULTS keys (off switch undiscoverable) | med | FIXED — `characters_enabled`, `contextual_characters_cap`, `max_character_updates` added |
| G1 | goal | `{{max_character_updates}}` has no supplier in §8.4's stage context — extraction would silently never run | med | FIXED — plan §8.4/§8.5 amended to supply it like `max_terms`; P3 implements + a fillability test |
| G2 | goal | condition 7's provider rule + the defaults equality v021 depends on are untested | med | FIXED — `case_characters_inheritance` j1–j9 in `test_provider_arrays.py` |
| C5 | conventions | README migrate narrative silent on v021 | low | FIXED — v021 sentence added |
| C6 | conventions | `--api-base` providers console marker unpinned | low | FIXED — `PROVIDERS_LINE` constant + check 3j |
| C7 | conventions | `case_22_v021` lacks the suite's uniform docstring | low | FIXED — docstring added |
| F1 | correctness | v021 report overclaims "so the job follows glossary again" — a layer-1 overlay authoring a DIFFERING characters block is exposed by the deletion | med | FIXED — report trimmed to the fact of the deletion; overlay edge documented in the docstring. The re-point itself is correct overlay resolution (authored wins), accepted |
| F2 | correctness | v021 config rewrite non-atomic | low | FIXED — `project.atomic_write_text` |
| F5 | correctness | shipped examples pin characters in layer 1; routing row silent | low | FIXED — routing-row clause (delete the key to restore inheritance) |
| F6 | correctness | `case_22_v021` never asserts the rewritten config loads / unreadable+non-dict untouched / siblings survive | low | FIXED — checks 22m–22p (behaviour was already correct by probe) |
| G3 | goal | `consensus_characters.md` placeholder contract unpinned | low | FIXED — `test_verify.py` i5-{job} loops every CONSENSUS_JOBS member, asserts EXACTLY the two placeholders |
| G4 | goal | "init creates characters.json" sentence unqualified | low | FIXED — SKILL + README "(on a fresh init or under --force)" |
| F3 | correctness | a FUTURE materializing migration recreates `providers.characters`, refreezing the job | low | ACCEPTED — recorded limitation: v021 is the current head and strips last, so the shipped chain is correct. Recommend excluding JOB_INHERITANCE jobs from `common.materialize_config` as future work (would reverse the §7.1 refutation's mechanism, so out of P2 scope) |

**Isolation heads-up (goal lens):** the main tree carries a modified `plan_…1b.md`, the untracked ledger, and an untracked `example/` translation project (its own git repo). These are at the repo ROOT, outside `check_isolation.py`'s watched scope (`novel-translator/` + `tests/`); `--verify` is re-run at the merge boundary to confirm.

**D2 closed.** Post-fix gate ×2 green (3723 checks) and isolation verified; P2 lands on `scratch/character-voice-sheet`.

## D3 — P3 pipeline (whole-branch round)

Three lenses dispatched on `minimax/MiniMax-M3` (effort on), read-only, auditing the WHOLE branch (P1+P2+P3) against the pinned §0 goal: **goal-conformance**, **correctness-and-security**, **conventions-and-docs**. All three landed. The goal lens executed **22 live probes** in temp dirs and re-verified every numbered condition against the then-current code, including after the correctness lens's fixes landed mid-audit (it re-read the moved files and re-ran every probe).

**Gate evidence.** P3 pre-audit: `73 passed, 0 failed (73 script(s), 3754 check(s))`, exit 0 ×2. Post-fix: `test_characters` 84, `test_characters_flow` 36 — both exit 0. Final full gate ×2: `73 passed, 0 failed (73 script(s), 3761 check(s))`, exit 0 each.

**Verified clean by execution (no defect):** C1 injection — top-`min(k,cap)` by (count, recency, source) with ranking applied pre-cap, longest-first nesting, no-match TRANSLATE prompt **byte-identical** to feature-off, block reaches TRANSLATE (every part) + FAITH + PATCH and nothing else; C3 — exactly one characters call per accepted chapter including after a PATCH round, zero on a FAITH-rejected chapter, resume-at-`TN_GENERATE` enters the stage **zero** times, unreadable AND wrong-shaped sheets enter, spend no call, warn once, leave the file byte-identical and keep the stage begin/end pair matched, cap rows skipped with a reason, verbatim re-emit writes nothing; C4/C5 — an untouched entry's manual edit survives while the stage's change lands, a malformed ENTRY is dropped with a reason while the good character still injects and the dropped entry stays on disk, `LLMExhausted` absorbed, `LLMFatal` propagates; C6 — 5 vs 6 calls, no stage event, and `characters.read` **never invoked** (proven by monkeypatching it to raise); C7 provider inheritance and arbitrator chain; C8 exactly 6/5; C9 init/migrate matrix. A real 2-block fan-out against dead endpoints still reaches `translated` with exactly one `[warn]`. No prose `#` comment added anywhere in `scripts/**.py`.

### Findings and dispositions (14 distinct; 2 medium, 12 low; no high)

| # | Lens | Finding | Sev | Disposition |
|---|---|---|---|---|
| G1 | goal | a failed `characters.json` write escapes the advisory guard and fails the chapter; worse, an exception raised inside the `finally` would REPLACE a propagating `client.LLMFatal` | med | FIXED — the flush is wrapped: a write failure becomes `characters.json could not be written (...) - wrote nothing` and the in-flight exception still propagates. Tests 12a/12b |
| C1 | conventions | the four new CHARACTER_UPDATE console markers were mirrored in no doc | med | FIXED — SKILL.md stage 6 names every marker shape, including the fifth (`characters.json: <reason>`) |
| G2 | goal | the post-flush `[ok]` line rebuilt the written set by SUBSTRING matching, so a prefix-named source (`林` vs `林凡`) suppressed another's confirmation | low | FIXED — exact reason-string equality; tests 13a/13b |
| K1 | correctness | `save_diff`'s read→write window could overwrite an edit landing between them | low | FIXED — the file is re-read immediately before the write and a change aborts the flush; unit 10a/10b |
| K2 | correctness | the `[ok]` line printed before the flush could claim an update a concurrent edit had discarded | low | FIXED — printed after the flush, counting only entries actually written; flow 5d |
| K4 | correctness | a non-numeric `contextual_characters_cap` / `characters_enabled` failed the chapter outside every guard | low | FIXED — both reads fall back to `config.DEFAULTS` |
| K5 | correctness | a verbatim re-emit of an over-long hand-written `voice` silently truncated it and stamped the entry | low | FIXED — the comparison truncates BOTH sides, so a re-emit is not a modification (§0.3) |
| C3 | conventions | `background_section`'s docstring still named only one caller extra | low | FIXED — names the neighbor/continuity and `[Character Voices]` parts |
| C4 | conventions | SKILL's "exactly 6 provider calls" omitted the off case | low | FIXED — "(5 with `characters_enabled: false`)" |
| C5 | conventions | "appended as the LAST part on the … prompts" was literally false | low | FIXED — "LAST part of the `[Background Information]` frame" |
| G4 | goal | the flush-abort / write-failure markers were not mirrored | low | FIXED — SKILL.md marker list + `file-formats.md` § characters.json |
| K3 | correctness | model-authored `voice`/`address_forms` text reaches the prompt unfiltered (`_oneline` collapses newlines, so no forged header line, but the marker text survives) and `address_forms` values are uncapped | low | ACCEPTED — the D12 class is already dispositioned (fakes route on `job` first) and the structural risk is bounded by the newline collapse. Follow-up recorded: cap `address_forms` values like `voice` |
| G3 | goal | a failed consensus fan-out prints literal `[FAIL]` markers while the chapter continues | low | ACCEPTED — pre-existing shared `consensus.py` console vocabulary (the glossary job prints the same); changing it would alter every job's output. Goal condition 5 itself holds (chapter translates, one `[warn]` names the cause) and the trace event already records `fatal: false` |

**D3 closed.** Whole-branch audit complete; the only deviation from the pinned goal (G1) is fixed and tested.
