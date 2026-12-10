# PLAN: Contextual Character & Voice Sheet (Phase 2 / 1B)

- **Date:** 2026-12-04
- **Scope:** Introduce a project-owned `characters.json` storing long-range character identity (aliases, pronouns, speech register/voice, and pairwise address forms), populated incrementally per chapter and injected contextually into `TRANSLATE`, `PATCH`, and `FAITH`.
- **Migration required:** **Yes (`scripts/migrations/v021.py`).** Introduces a new project-owned file (`characters.json`) and new shipped prompt template(s).
- **Amended:** 2026-12-10 by the orchestrator, after checking every mechanical claim against the repo. §0 pins the goal every audit tests against; §7 records what the repo contradicts; §8–§12 are the design, phases, test surface, doc surface and recorded decisions, and they supersede §3–§6 wherever the two differ.
- **Ledger:** `AUDIT-2026-12-10-character-voice-sheet.md`
- **Gate:** `PYTHONIOENCODING=utf-8 uv run <checkout>/tests/run_all.py`. The 1A ledger records the plain run failing on this machine's cp1252 console (`test_glossary_context`, `test_speech_gate`).

---

## 0. Pinned functional goal (round-invariant; every audit tests against this)

> A translation project keeps a project-owned `characters.json` holding long-range
> character identity — canonical source name, source-language aliases, canonical
> English name, pronouns, a short voice note, and how that character addresses each
> other character. Every chapter injects a `[Character Voices]` block, listing only
> the characters that actually appear in that chapter's source, into the TRANSLATE,
> PATCH and FAITH prompts; and after the chapter is accepted, one extraction call
> proposes additions and material updates, which are merged into `characters.json`
> without ever overwriting a concurrent manual edit to an entry the stage did not
> touch. The feature is advisory: it never fails a chapter on account of its own data,
> its prompt templates, or the model's response, and a project that turns it off
> behaves exactly as it did before it existed. A permanent provider refusal
> (`client.LLMFatal`) still stops the run, as it does at every other stage.

**Success condition (decidable):**

1. **Contextual injection.** Given a sheet of N characters and a chapter whose source
   mentions k of them (by `source` or any `alias`), the TRANSLATE prompt (every part),
   the FAITH prompt and the PATCH prompt each carry a `[Character Voices]` block
   listing the top `min(k, contextual_characters_cap)` of those k characters —
   ranked by occurrence count, then by `last_updated_chapter` recency, then by
   `source` — and no other prompt carries it. The ranking is applied to the WHOLE
   matched set before the cap: the delegated matcher is called uncapped (§8.6). With
   no matching character the block is absent and the prompt bytes are unchanged.
2. **Longest-first matching.** A character whose alias is a substring of another
   character's `source` is credited only for the longer string's occurrences, exactly
   as `glossary.contextual` does: one cross-entry longest-first alternation, each
   character credited at most once per occurrence.
3. **Incremental extraction.** After FAITH accepts a chapter, exactly one
   `characters`-job TASK runs — one provider call with single-block jobs, N
   candidates plus one arbitration call when the job fans out. Two carve-outs: a
   chapter resumed from a draft saved at `TN_GENERATE` or later never enters the
   stage (0 calls), and a chapter whose sheet was unreadable enters it and spends no
   call. Its proposals merge by `source`: `aliases` union (order-preserving, deduped);
   `pronouns` set only when non-blank and never downgrading a known pronoun to
   `"unknown"`; `voice` replaced only by a non-blank value and truncated to 160
   characters; `address_forms` merged per target; `first_seen_chapter` preserved;
   `name` forced to the glossary's `translation` ONLY when a glossary entry's own
   `source` equals that source exactly and its `translation` is non-blank — a
   VARIANT match does not pin, and an absent or blank proposed `name` leaves the
   stored one alone. `last_updated_chapter` is stamped ONLY on an entry a proposal
   actually changed; an entry no proposal names, and a verbatim re-emit that changes
   no field, are NOT modified and NOT stamped. A row that is not an object with a
   non-blank string `source`, or that carries a malformed optional field, is skipped
   with one `[warn]` line and the other rows still land. `{"updates": []}` writes
   nothing. At most `max_character_updates` rows are applied per chapter, and a row beyond the cap is SKIPPED WITH A REASON like any other skipped row — nothing is dropped invisibly.
4. **Concurrent-edit safety.** An edit made to `characters.json` while a chapter is in
   flight survives the stage's write. Precedence is explicit: an entry the stage did
   not modify keeps the file's value; an entry the stage DID modify takes the stage's
   value UNLESS the on-disk entry also differs from the chapter-start snapshot, in
   which case the manual edit wins and one `[warn]` names it. The stage's own changes
   still land everywhere else. This mirrors `pipeline._save_glossary_changes` and is
   proven the same way (`tests/test_glossary_concurrent_edit.py`), with one added
   invariant the glossary gets for free and this module must state: `snapshot` stores
   COPIES and `apply_updates` REPLACES entry dicts (§8.6).
5. **Advisory.** A malformed response, a missing or unfilled prompt template, an
   unreadable or wrong-shaped `characters.json`, a failed consensus fan-out, or a
   provider that exhausted its retries (`client.LLMExhausted`) never fails a chapter:
   it still reaches `translated`, exactly one `[warn]` line names the cause, and an
   unreadable file is left byte-identical (no model call is spent on a result that
   cannot be persisted). Only `client.LLMFatal` — a permanent provider refusal —
   propagates. A malformed ENTRY in an otherwise readable sheet is dropped at read
   time with a reason naming it, so the per-attempt matcher can never raise.
6. **Off means off.** With `characters_enabled: false` a chapter's stage sequence,
   model calls, trace events and prompt bytes are exactly what they were before this
   feature existed: no `CHARACTER_UPDATE` stage event, no characters call, no
   `[Character Voices]` block, and `characters.json` is not even read.
7. **Provider default.** A project that authors `providers.characters` in no layer
   resolves the characters job to the `glossary` job's blocks (endpoint, model, auth
   and fan-out width), and its arbitrator to `providers.consensus_glossary` and then
   the global `providers.consensus`. An authored `providers.characters` or
   `providers.consensus_characters` wins.
8. **Bound.** A clean chapter costs exactly **6** provider calls (TRANSLATE, FAITH,
   GLOSSARY_EXPAND, CHARACTER_UPDATE, TN_GENERATE, recap) with single-block jobs; with
   `characters_enabled: false` it costs exactly 5. The FAITH/PATCH bounds are
   unchanged.
9. **Project data shape.** `init` creates an empty `characters.json`; `init --force`
   resets it; the preserve branch (config.json absent, other project state present)
   preserves it and names it in the console line. A re-`init` on a project that HAS
   config.json exits non-zero with the existing `CliError` and leaves the file
   untouched — that is the shipped guard, not a new behaviour. `characters.json` joins
   the `existing_state` predicate, so a project holding ONLY a sheet is preserved
   rather than reset. `migrate` (v021) creates the file for an existing project while
   leaving one that already exists untouched.

---

## 1. Goals & Non-Goals

### Goals
1. Keep `recap.md` focused on plot beats (120 words) while moving persistent character state (pronouns, voice, address forms) into `characters.json`.
2. Reuse the longest-first alternation matcher from `glossary.py` so only characters appearing in the current chapter are injected into `[Character Voices]` inside `[Background Information]`.
3. Persist `characters.json` using the same diff-based merge pattern as `_save_glossary_changes` so concurrent manual edits are never overwritten.
4. Default extraction to the existing `providers.glossary` job (with an optional `providers.characters` override) so existing `config.local.json` files work without breaking changes.

### Non-Goals
- No full-novel entity graph or automated relationship visualization.
- No retroactive backfill across already-translated chapters unless the user explicitly runs a maintenance command (future follow-up).

---

## 2. Data Model & Storage (`characters.json`)

Registered in `novel-translator/scripts/lib/project.py` under `paths(project_dir)["characters"] = project_dir / "characters.json"`.

```json
{
  "version": 1,
  "characters": [
    {
      "source": "林凡",
      "aliases": ["凡哥", "林师兄"],
      "name": "Lin Fan",
      "pronouns": "he/him",
      "voice": "terse, dryly sarcastic; drops honorifics with peers, formal with elders",
      "address_forms": {
        "苏婉": "calls her 'Junior Sister Su' publicly, 'Wan'er' in private"
      },
      "first_seen_chapter": "CHAPTER_0001.md",
      "last_updated_chapter": "CHAPTER_0012.md"
    }
  ]
}
```

### Field Rules
- `source` (`str`, primary key): Canonical source-language name.
- `aliases` (`list[str]`): Source-language nicknames, titles, or shortened names used to match the character in chapter text.
- `name` (`str`): Canonical English name (must stay consistent with `glossary.json`).
- `pronouns` (`str`): e.g. `"he/him"`, `"she/her"`, `"they/them"`, `"unknown"`.
- `voice` (`str`, <= 160 chars): Concise speech register, cadence, and personality cue.
- `address_forms` (`dict[str, str]`): Map of target character's `source` name -> how this character addresses them.
- `first_seen_chapter` / `last_updated_chapter` (`str`): Chapter filename stamps.

---

## 3. Config & Migration

### 3.1 `novel-translator/scripts/lib/config.py`
Add to `DEFAULTS`:
```python
"contextual_characters_cap": 30,
"characters_enabled": True,
```
- Provider resolution: `providers.characters` is optional; when absent, fall back to `providers.glossary` (and `providers.consensus_glossary` if consensus is enabled).

### 3.2 `novel-translator/scripts/migrations/v021.py`
- Bump `CURRENT_SCHEMA_VERSION` from `20` to `21`.
- Create `characters.json` with `{"version": 1, "characters": []}` if it does not already exist in the project directory.
- Sync new shipped template `character_extract.md` into the project overlay via `migrations/common.py`.
- Register `v021` in `scripts/migrations/__init__.py`.

---

## 4. Module Design (`novel-translator/scripts/lib/characters.py`)

New module mirroring `glossary.py` conventions (docstrings only, no prose `#` comments):
- `load(path) -> dict` / `save(path, data)`: Atomic UTF-8 JSON read/write with BOM tolerance.
- `contextual(data, source_text, cap=30) -> list[dict]`:
  - Build a longest-first regex alternation over all `source` and `aliases` strings (same matching mechanics as `glossary.contextual`).
  - Rank matched characters by frequency in `source_text` (tie-breaking by `last_updated_chapter` recency) and cap at `cap`.
- `render_section(matched_chars) -> str`:
  - Returns `""` if `matched_chars` is empty.
  - Otherwise renders a compact block:
    ```text
    [Character Voices]
    - Lin Fan (林凡 / 凡哥, he/him): terse, dryly sarcastic; formal with elders. Address: 苏婉 -> "Junior Sister Su" publicly, "Wan'er" in private.
    ```
- `apply_updates(data, updates, chapter_name) -> tuple[dict, set[str]]`:
  - Merges LLM-emitted additions/updates by `source` key (unioning `aliases`, updating `pronouns` only when non-empty and not downgrading a known pronoun to `"unknown"`, updating `voice`, and merging `address_forms`).
  - Returns `(updated_data, modified_sources)` for diff-based persistence.
- `save_diff(path, snapshot, current, modified_sources)`:
  - Reloads on-disk `characters.json`, applies only entries in `modified_sources`, and writes atomically so manual edits to other characters during a batch run are preserved.

---

## 5. Prompt Template & Pipeline Integration

### 5.1 New: `novel-translator/assets/templates/character_extract.md`
- Inputs: current chapter source text, translated chapter text, and the **already-known** characters matched in this chapter (so the model does not re-emit unchanged entries).
- Output schema (`CHARACTER_UPDATE_SCHEMA`):
  ```json
  {
    "type": "object",
    "required": ["updates"],
    "properties": {
      "updates": {
        "type": "array",
        "items": {
          "type": "object",
          "required": ["source", "name"],
          "properties": {
            "source": { "type": "string" },
            "aliases": { "type": "array", "items": { "type": "string" } },
            "name": { "type": "string" },
            "pronouns": { "type": "string" },
            "voice": { "type": "string" },
            "address_forms": {
              "type": "object",
              "additionalProperties": { "type": "string" }
            }
          }
        }
      }
    }
  }
  ```
- Prompt rules:
  - Emit **only** new named characters or material updates (newly revealed gender/pronouns, new alias, or changed address form/register).
  - Return `{"updates": []}` when nothing changed.
  - Never invent pronouns if ambiguous in the source text (use `"unknown"`).

### 5.2 Pipeline Integration (`novel-translator/scripts/lib/pipeline.py`)
1. **Injection:** In `background_section(...)`, append `characters.render_section(matched_chars)` when `cfg["characters_enabled"]` is `True` and `matched_chars` is non-empty. This automatically feeds `[Character Voices]` into `TRANSLATE`, `PATCH`, and `FAITH`.
2. **Extraction:** Run `CHARACTER_UPDATE` right after `GLOSSARY_EXPAND` (before `FINALIZE`) when `cfg["characters_enabled"]` is `True`.
3. **Persistence:** Snapshot `characters.json` at chapter start and flush via `characters.save_diff(...)` in `finally:` alongside `_save_glossary_changes`.
4. **Reviewer awareness (`faithfulness.md`):** Add one line under consistency checks: flag pronoun flips or obvious speaker-register contradictions against `[Character Voices]` as `major` issues.

---

## 6. Docs & Verification

### 6.1 Documentation Mirrors (same commit, per `AGENTS.md`)
- `novel-translator/references/file-formats.md`: Document `characters.json` schema, `contextual_characters_cap`, `characters_enabled`, `providers.characters` fallback, and `character_extract.md`.
- `novel-translator/SKILL.md` & `novel-translator/README.md`: Document the character voice sheet in the project layout and stage flow.

### 6.2 Tests
- `tests/test_characters.py`:
  - Longest-first alias matching and `contextual_characters_cap` ranking.
  - `apply_updates` merge rules (alias union, pronoun preservation, `address_forms` merge).
  - Concurrent manual edit safety via `save_diff`.
  - Injection into `background_section` and end-to-end mock-server extraction.
- `tests/test_migrate.py`:
  - `v020 -> v021` creates empty `characters.json` and syncs `character_extract.md`, while leaving an existing `characters.json` untouched.
- Run full suite (`python tests/run_all.py`) and verify zero prose `#` comments in `scripts/**.py`.

---

## 7. What the repo contradicts in §3–§6

Checked against the working tree at 69caa91 (main). Each correction is a fact about the code, not a preference.

- §3.2 "Register `v021` in `scripts/migrations/__init__.py`" — dropped. `migrations.chain()` discovers `v*.py` by filename, imports each and validates `VERSION == NNN`; there is no registry, and `current_version()` is the chain head. `v020.py` is the head, so `v021.py` is next.
- §3.2 "Bump `CURRENT_SCHEMA_VERSION` from 20 to 21" — dropped: no such constant exists anywhere in the package.
- §3.1 "Provider resolution" — the fallback to `providers.glossary` is a NEW inheritance rule (§8.2); the shipped rule is translator-inheritance for every unauthored job.
- §4 "`load(path)` / `save(path, data)`" — replaced by the `read`/`save`/`save_diff` surface in §8.6, because the stage must distinguish "missing" from "unreadable" and a bare `load` cannot.
- §5.2.2 "right after GLOSSARY_EXPAND (before FINALIZE)" — there is no FINALIZE stage; `CHARACTER_UPDATE` goes into `pipeline.STAGES` between `GLOSSARY_EXPAND` and `TN_GENERATE`.
- §5.2.3 "flush via `characters.save_diff(...)` in `finally:` alongside `_save_glossary_changes`" — there is no chapter-level `finally`; the flush is the `finally:` of the stage block itself, as GLOSSARY_EXPAND does at `pipeline.py:2781-2782`.
- §5.2.1 "In `background_section(...)`, append ..." — `background_section(*parts)` takes parts; the block is appended as the last part at the three call sites that carry it (§8.3).
- §6.2 "`tests/test_characters.py`" — split into `tests/test_characters.py` (unit) and `tests/test_characters_flow.py` (integration), following the 1A maintainer decision D5.
- §6.2 "`python tests/run_all.py`" — the gate is the `uv run` command in the header. `run_all.py` runs each suite with the parent interpreter, so a suite's own PEP 723 header is not resolved, and a suite that prints no `N passed, M failed` line counts as failed.
- §1 Goal 1 "Keep `recap.md` focused on plot beats" — `assets/templates/recap.md` is NOT edited. §5 names only `character_extract.md` and `faithfulness.md`, and the recap already caps at 120 words of plot; the goal reads as a statement about where character state lives, not as a template change.
- Not in the plan, required by the repo: `assets/templates/.history.json` must record the current sha256 of `faithfulness.md` (edited), `character_extract.md` and `consensus_characters.md` (new) — `tests/test_template_assets.py:62-88` fails otherwise — and v021 is the migration that carries them.
- Not in the plan, required by the repo: `consensus_characters.md` must ship, because `tests/test_verify.py:1071-1078` requires every `config.CONSENSUS_JOBS` member to resolve its own arbitration template.
- Not in the plan, required by the repo: the four shipped example overlays (`config.local.example.{zai,minimax,anthropic,mixed}.json`) must name `characters` — `tests/test_sync_config.py:737-738` checks that every `PROVIDER_JOBS` member is named.

### 7.1 P1 audit refutations (2026-12-10, six lenses)

- **"v021's strip is dead code because `characters` is a new job"** — REFUTED. `common.materialize_config` folds `config.load_config` with the CURRENT `PROVIDER_JOBS`, and v001/v002/v003/v004/v007/v008/v011 all call it. A version-0 project walking the whole chain in one pass gets `providers.characters` written by those earlier steps; `v016._strip_providers` removes default-valued KEYS and the retired endpoint but keeps the block, so a normalized `{base_url, model}` survives it — authored, and frozen against later `providers.glossary` edits. The strip is needed.
- **"recap.md must change because it still carries characters"** — REFUTED. Editing it would itself break condition 6's byte-identity-when-off, and §5 names only two templates. The recap's character content is plot-adjacent prose, not the persistent identity store; §1 Goal 1 is about where the SHEET lives.
- **Suspects checked and cleared by the feasibility lens** (so §10 need not list them): `test_ping.py` asserts no total job-line count and the characters arbitrator dedupes onto the global block; `test_retry_lazy_clear.py`, `test_main_exit_codes.py` and `test_log_routing.py` all stub `pipeline.run_chapter`, so a new stage never reaches them; `test_sync.py` has no provider references; `mock_server.py` falls back to the translation shape rather than raising.
- **Arbitrator identity contract holds**: `consensus_provider(cfg, "characters")` delegating to `consensus_provider(cfg, "glossary")` still returns the global block OBJECT itself when no per-job key is authored, so `tests/test_provider_arrays.py:445` stays true.
- **Residual risk**: the feasibility lens verified 6 of §11's ~40 doc-mirror line anchors. The implementer must re-check each anchor against the live file before editing it, not trust the number.

## 8. Design

### 8.1 Data model (`characters.json`)

§2's schema, unchanged. Storage rules:

- `project.paths(project_dir)["characters"] = project_dir / "characters.json"`.
- Read with `utf-8-sig`; write with `project.atomic_write_text(..., newline="\n")`, `ensure_ascii=False, indent=2`, one trailing newline — the `glossary.save` / `story.save_state` conventions.
- `read(project_dir) -> tuple[dict, str | None]`: a missing file gives (empty sheet, None); an unreadable or wrong-shaped file gives (empty sheet, a short reason) and prints NOTHING, so the caller owns the console line and its chapter tag.
- **Per-entry sanitization is part of `read`, not optional.** A readable file whose entries are malformed must not reach the matcher: `glossary.contextual` sorts matchables with `len(s)` (`glossary.py:554`), so a `"source": 123` raises `TypeError`, and the per-attempt call at `pipeline.py:2258` sits OUTSIDE every try/except — it would escape `run_chapter` and mark EVERY chapter needs-review. `read` keeps only entries that are dicts with a non-blank string `source` and returns a reason naming how many entries were dropped. **It DROPS, it never COERCES**: a kept entry is a verbatim copy of the disk entry, and a malformed optional field (a numeric `voice`, a string `aliases`) is left exactly as read and ignored by the matcher and the renderers rather than rewritten. Coercion would break the disk-wins comparison in `save_diff` — a coerced entry differs from the raw disk entry with no user edit at all, so the stage's legitimate change would be dropped and falsely reported as "kept your edit". `characters.contextual` additionally filters non-str matchables before delegating, and the renderers skip non-str fields, so the invariant holds even for a hand-built sheet.
- The stage never deletes a character, so `save_diff` has no removal branch.

### 8.2 The `characters` provider job

- `config.PROVIDER_JOBS` gains `"characters"` immediately BEFORE `"consensus"` — `tests/test_provider_arrays.py:51` and `tests/test_verify.py:1057` pin `PROVIDER_JOBS[-1] == "consensus"`. `CONSENSUS_JOBS` is derived, so `consensus_characters` becomes a legal arbitrator key and the job joins the fan-out refusal check.
- `PROVIDER_DEFAULTS["characters"] = {"model": None, "temperature": 0.2, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False}` — glossary's shape, and it must stay EQUAL to glossary's key-for-key: `tests/test_provider_arrays.py:273-277` compares each job against its own defaults, so an added or dropped key silently breaks a suite §10 otherwise leaves alone.
- `JOB_INHERITANCE = {"characters": "glossary"}`: in `_normalize_providers`, a `characters` authored in no layer takes `_provider_blocks(providers, "glossary")`, and the translator's list when glossary is unauthored too. Every other job keeps translator-inheritance.
- `ARBITRATOR_INHERITANCE = {"characters": "glossary"}`: `consensus_provider(cfg, "characters")` returns the authored `providers.consensus_characters` block, else `consensus_provider(cfg, "glossary")` (so `consensus_glossary`, else the global `consensus`).
- `cmd_init --api-base` authors every job in `PROVIDER_JOBS` EXCEPT `characters`, so a fresh project keeps the inheritance instead of pinning the job to the endpoint's default model. The reason belongs in the function's docstring and in `file-formats.md`, never in a comment.
- That exception makes `translate.py:363`'s `[init] providers: {api_base} (every job)` FALSE, so the line changes to `[init] providers: {api_base} (every job except characters, which follows glossary)`. No test asserts the old string (verified by grep across `tests/`), and no `.md` carries it today, so §11 adds the mirror rather than repairing one.
- `cmd_init`'s `existing_state` predicate (`translate.py:394-398`) gains `paths["characters"].is_file()`. Without it a project holding ONLY a sheet falls into the RESET branch and loses it without `--force`. The three literal console strings pinned by `tests/test_init_reset.py:68-72` name the sheet too, and that suite is updated in the same phase.
- v021 **DELETES the `providers.characters` key** when its blocks are exactly equal to the raw `providers.glossary` blocks (or to `providers.translator` when glossary is absent). Deletion, not a rewrite: only removing the key restores the inheritance, and rewriting an already-equal block is a no-op that leaves the job frozen. Both sides are normalized to block lists first (a bare dict wraps to a one-element list, per `config._provider_blocks` and the `v020._blocks` precedent) and compared with `==`, so block ORDER matters and key order within a block does not. A block that differs in any value is authored and is left alone.
- **This deletion breaks two existing checks, and updating them is part of P2.** `tests/test_migrate.py:253` (1i) asserts `sorted(disk["providers"]) == sorted(config.PROVIDER_JOBS)` on the RAW disk after the full chain walk, and `:259` (1j2) iterates `PROVIDER_JOBS` indexing `disk["providers"][job]` — which raises `KeyError("characters")` BEFORE `check()` runs, aborting the suite with a traceback so it prints no `N passed, M failed` line and the gate counts it failed. **THREE** checks exempt the inheriting `characters` job, with the reason carried in the CHECK NAME (tests carry no comments): 1i, 1j2, and **9l at `:1001-1004`**, a second full-chain walk (the v6 fixture) with the identical `sorted(disk["providers"]) == sorted(config.PROVIDER_JOBS)` assertion. `9b` at `:937` is NOT affected — it calls v007 directly, so v021 never runs in that chain. The strip necessarily fires on that fixture: `FIXTURE_CFG` authors only `providers.translator`, so after v016 both glossary and characters are exactly `{"base_url": ..., "model": "m1"}`.

### 8.3 Injection

- The sheet is read ONCE per chapter, next to `g = glossary.load(project_dir)`, and `characters.contextual(...)` runs per attempt next to `glossary.contextual(...)` (`pipeline.py:2258`), over `body_for_counts`.
- `render_section(matched)` is appended as the LAST part of `background_section(...)` at exactly three sites: TRANSLATE's `chunk_background` (first-part branch and continuity branch), FAITH's `faith_extra["background_section"]`, and PATCH's `background_section`. `build_ctx`'s default (GLOSSARY_EXPAND, TN_GENERATE) does NOT carry it.
- Both are gated on `_cfg_value(cfg, "characters_enabled")`; when false the sheet is never read.
- Rendering: the header `[Character Voices]`, then one line per character — `- {name} ({source} / {alias} ..., {pronouns}): {voice}` plus ` Address: {target} -> {form}; ...` when `address_forms` is non-empty. An empty or `"unknown"` `pronouns` drops the pronoun clause, an empty `voice` drops the voice clause, an empty `name` falls back to `source`. No timestamps, no counts.
- The block ends with ONE guidance line, and this is the whole of the reviewer-awareness change (§8.7). It is **prompt-agnostic**: it says these entries record what earlier chapters established and are evidence for pronoun and register consistency. It must NOT name a task number or a verdict rule — the block reaches THREE prompts, and only `faithfulness.md` has a "task 1" that is a pronoun/register check (`translation.md`'s item 1 is "Structure Preservation", `translation_patch.md`'s is "Scope"), so a numbered reference would name a task that does not exist in two of the three. It is deliberately NOT verdict-bearing. Because the line travels inside the block, it reaches FAITH only when a character matched, and a project with a customized `faithfulness.md` gets it too.
- The guidance line is SHIPPED text and therefore fully controllable, so it obeys the same token ban as the extraction template (§8.5): no `verdict`, `terms`, `notes`, `note`, `recap`, `### Source Data`, `Flagged Terms`.
- The adapted view passed to `glossary.contextual` carries the FULL entry dicts (`dict(c, variants=c.get("aliases") or [])`), not a source/variants-only projection: `glossary.contextual` returns the very dicts it was handed, and the renderers need `name`, `pronouns`, `voice` and `address_forms` off the returned tuples.

### 8.4 The CHARACTER_UPDATE stage

- `STAGES` gains `"CHARACTER_UPDATE"` between `GLOSSARY_EXPAND` and `TN_GENERATE`; `_STAGE_IDX` follows; `STATE_VERSION` stays 2 (a draft saved at an earlier stage resumes into it; one saved at `TN_GENERATE` or later never runs it).
- Guard: `if failed_stage is None and start_idx <= _STAGE_IDX["CHARACTER_UPDATE"] and _cfg_value(cfg, "characters_enabled")`. When disabled the stage is NOT entered — no `stage_enter`, no console line, no `stages_run` entry, no model call (success condition 6).
- When the sheet was unreadable the stage is entered, prints ONE tagged `[warn]` naming the reason, spends no model call, calls no `save_diff`, and still runs `stage_exit` so the begin/end event pair stays matched. The exit is NOT a bare `return` inside the try that would skip `stage_exit` or let the `finally` emit a second warn for the same cause.
- Body, mirroring GLOSSARY_EXPAND: `before = characters.snapshot(data)`; `stage_enter("CHARACTER_UPDATE")`; `advance("CHARACTER_UPDATE")`; `tpl = _load_template(templates_dir, "character_extract.md")`; `prompt = fill(tpl, {**build_ctx(lines, extra={"known_characters": characters.render_known(matched)}), "max_character_updates": str(int(_cfg_value(cfg, "max_character_updates")))}, "character_extract.md")`; `resp = _chat(project_dir, cfg, "characters", prompt, json_schema=CHARACTER_UPDATE_SCHEMA, chapter=file, arbitration="characters")`; `client.extract_json`; validate that `updates` is a list; `data, modified, skipped = characters.apply_updates(data, updates, file, g)`; `log_result("character_update", proposed=len(updates), applied=sorted(modified), skipped=skipped)`; `finally: characters.save_diff(project_dir, data, before, modified)`; `stage_exit`.
- **The call NAMES its arbitration (`arbitration="characters"`), and that is load-bearing.** `consensus._resolve_template` builds `consensus_{arbitration or job}.md` (`consensus.py:109`), so the SAME `consensus_characters.md` merges and the arbitrator block is still the job's. What changes is the failure RECORD: `_log_fatal` emits `{"fatal": false, "arbitration": ...}` only when an arbitration is named (`consensus.py:206-210`, whose docstring says "With `arbitration` set the failure is the CALLER's to judge"). Without it the event and the `[FAIL]` line announce "the run stops" — and this stage then absorbs the failure and exits 0, so the run's own record would claim a stop that never happened. Naming it makes the record honest and is the repo's own sanctioned mechanism, not a workaround.
- **Error guard — deliberately NOT GLOSSARY_EXPAND's.** `except client.LLMFatal: raise` then `except Exception as exc:` one `[warn]` and continue. The blanket `except PipelineError: raise` is wrong here for two verified reasons: (a) `_load_template` and `fill` raise `PipelineError`, so one unfilled placeholder in the new shipped template would fail EVERY chapter of EVERY project, since `characters_enabled` defaults True; (b) `consensus.py`'s failure policy is TERMINAL with no survivor fallback, so a multi-block glossary job's transient candidate failure would abort a run that previously completed. Catching `LLMFatal` preserves the permanent-refusal channel `errors.py` exists to protect while making the stage genuinely advisory. The precedent is the repo's own: `consensus.py`'s docstring says of an arbitration-named call that "the decision is its caller's", and PATCH already exercises that discretion. `LLMExhausted` is absorbed here on purpose — a resumable provider outage must not cost a chapter for an advisory sheet.
- Console — the STAGE owns every line, and each carries `{tag}`: `{tag} [ok] characters: N updated (src1, src2)` only when N > 0; `{tag} [warn] skipped character update: {reason}` per malformed row; `{tag} [warn] character extraction failed - continuing: {type}: {msg}` on any absorbed failure; `{tag} [warn] skipped character update: {reason}` for an unreadable sheet at entry; `{tag} [warn] characters: kept your edit to {source}` when a concurrent manual edit wins. `save_diff` prints NOTHING — it returns the reasons and the stage prints them, so no path can emit zero or two warns for one cause. No new marker kind: `[ok]` and `[warn]` only.

### 8.5 Prompt and schema

- `assets/templates/character_extract.md` placeholders: `source_lang`, `target_lang`, `chapter_title`, `source_lines`, `translation_lines`, `known_characters`, `max_character_updates`. It states: emit only a character not already listed, or a material update (newly revealed pronouns, a new alias, a changed address form, a changed register); return `{"updates": []}` when nothing changed; never invent pronouns — use `"unknown"`; `voice` is one clause of at most 160 characters.
- It must NOT contain any token the existing fake providers route on: `"verdict"`, `"terms"`, `"notes"`, `"note"`, `"recap"`, `### Source Data`, `Flagged Terms` (verified complete for every gate-suite fake). Its final line must contain the literal `"updates"`. Test fakes route on `job == "characters"`, never on prompt text.
- **The ban is not sufficient on its own, because the INJECTED block carries model-authored free text.** A stored `voice` or `address_forms` value containing `verdict` or a quoted `"notes"` lands in the TRANSLATE/FAITH/PATCH prompt, where a `job == "characters"` branch cannot help — the contaminated prompt IS the translator's. So every prompt-sniffing fake must route on `job` FIRST and only fall back to sniffing for jobs it does not name (§10 lists them). The block's placement is verified safe for the source-array parse: `{{background_section}}` precedes `### Source Data` in `translation.md`. The SHIPPED guidance line obeys the same ban (§8.3). `tests/mock_server.py` is the exception that proves the rule: it is an HTTP mock with no job concept and routes purely on prompt text, so it cannot route on `job` — but it is the manual review-e2e kit, not a gate suite, and its balanced-array fallback degrades the extra characters call to the advisory warn path rather than raising.
- `known_characters` is a JSON array (`ensure_ascii=False`) of the matched entries' `source`, `aliases`, `name`, `pronouns`, `voice`, `address_forms` — the same SET the prompts receive, but a larger RENDERING: JSON field names and quoting make it roughly 1.4x the compact block, about 11-12k characters at cap 30 with 160-character voices. `build_ctx` already serializes the whole chapter twice (`source_lines`, `translation_lines`), so this is an addition to an already large prompt, not a free one.
- `max_character_updates` (DEFAULTS, 15) caps the rows applied per chapter, mirroring `glossary_expand.md`'s `At most {{max_terms}} terms`; the template states the cap and `apply_updates` enforces it. Without a cap a model that re-emits every known character drives both the response length and the number of carried entries. **The stage SUPPLIES `max_character_updates` in the fill mapping** (`{**build_ctx(...), "max_character_updates": str(int(_cfg_value(cfg, "max_character_updates")))}`), exactly as GLOSSARY_EXPAND supplies `max_terms` at `pipeline.py:925-930`: `build_ctx` carries NO cap placeholders, so `fill(tpl, build_ctx(...))` without it raises `PipelineError` on the unfilled `{{max_character_updates}}` — absorbed by the advisory guard, that would silently skip extraction on EVERY chapter. P3's integration suite must fill the template with the stage's own context and assert no unfilled placeholder.
- `CHARACTER_UPDATE_SCHEMA` is §5.1's with three changes: `"additionalProperties": false` on the root object and on each item (the 1A finding F18); item `required` is `["source"]` ONLY, so `name` is optional; and the prompt tells the model to copy `name` from the rendering it can see in `translation_lines` and to OMIT it when no rendering is established. Requiring `name` would force an invented English name that then propagates into every later chapter, and on a schema-enforcing provider a name-less row rejects the WHOLE response, making §0.3's per-row skip unreachable. `additionalProperties: false` is verified to survive both transports verbatim (`client.py:685-689` OpenAI, `:1019-1021` Anthropic).
- `assets/templates/consensus_characters.md` arbitrates a characters fan-out on evidence: a candidate that invents a pronoun or an address form the chapter does not show loses to one that does not. Its contract is PINNED: it carries EXACTLY `{{task_prompt}}` and `{{candidates_section}}` and no other placeholder — `consensus.chat` supplies only those two keys (`consensus.py:357-360`), so a third raises `PipelineError` inside the arbitrator. It must also close with an explicit instruction to return `{"updates": [...]}` in exactly the task prompt's format, following `consensus_glossary.md`'s precedent: the schema is passed to the arbitrator, but the SHAPE comes from the wording, and without that sentence an arbitrator returning a bare array silently loses the whole extraction.

### 8.6 `lib/characters.py`

Docstrings only, no prose comments (`AGENTS.md`).

- `empty() -> dict` — `{"version": 1, "characters": []}`.
- `read(project_dir) -> tuple[dict, str | None]` — §8.1, including the per-entry sanitization.
- `save(project_dir, data) -> None`.
- `snapshot(data) -> dict[str, dict]` — keyed by `source`, storing a **COPY** of each entry dict (nested lists and dicts copied too). NOT the `_glossary_terms_snapshot` reference shape: that shape stores the live dicts, and `_save_glossary_changes` only works because `glossary.upsert` REPLACES the dict (`glossary.py:479`). With references plus in-place mutation every comparison is identity-equal, the diff is always empty, and the stage reports `[ok] characters: N updated` while persisting NOTHING.
- `contextual(data, body, cap) -> list[tuple[dict, int]]` — delegates to `glossary.contextual` over an adapted view that carries the FULL entry dicts (§8.3), **called UNCAPPED** (cap = the population size) because `glossary.contextual` sorts `(-count, source)` and truncates at its own cap (`glossary.py:570-571`); truncating there would silently discard the recency tie-break at the cap boundary. Then rank `(-count, -recency, source)` here — recency is the numeric part of `last_updated_chapter` when it matches `project.CHAPTER_RE`, else 0 — and only then `[:cap]`. Non-str matchables are filtered before delegating.
- `render_section(matched) -> str` and `render_known(matched) -> str` — §8.3 and §8.5; `""` for an empty list.
- `apply_updates(data, updates, chapter_name, glossary=None, max_updates=15) -> tuple[dict, set[str], list[str]]` — (data, modified sources, skip reasons). §0.3's merge rules. **REPLACES entry dicts; never mutates one in place, and never touches an entry no proposal names** — no default-key normalization of untouched entries, or every entry would differ from the snapshot and the flush would carry the whole sheet. An entry joins `modified` only when a field VALUE actually changed; a verbatim re-emit is not a modification and is not stamped. `name` is pinned only on an exact glossary `source` match with a non-blank `translation`. `source` and every accepted string field must be non-blank after `strip()`. At most `max_updates` rows are applied; each row beyond the cap contributes a skip reason naming the cap, so the console records it.
- `save_diff(project_dir, data, before, modified) -> list[str]` — returns reason lines and **prints NOTHING**; the stage owns the console and the tag. **Re-read the file RAW** (`json.loads` with `utf-8-sig`, NOT the sanitizing `read`): the fresh copy must still contain the entries `read` dropped, or the flush would silently delete the user's malformed entries from disk. Because `read` never coerces, `before[source]` and the raw disk entry are comparable verbatim. Then:
  - unreadable → return one reason, write nothing;
  - **missing at flush while `before` was non-empty** → return one reason, write nothing. Treating a mid-flight deletion as an empty sheet would write back only the stage's entries and drop every unmodified character;
  - for each `source` in `modified`: if the disk entry exists and differs from `before[source]`, the MANUAL EDIT WINS — skip it and return a "kept your edit" reason; otherwise carry the stage's entry onto the fresh copy. A new source is added unless the disk already has it, in which case the disk wins;
  - entries outside `modified` are never written;
  - a `changed` guard mirrors `pipeline.py:1786/1799-1800`: save only when something actually changed, so a no-op chapter neither reformats the file nor moves its mtime nor produces a content-free project commit.

### 8.7 `assets/templates/faithfulness.md` — NOT EDITED

§5.2.4's reviewer-awareness intent is delivered by the guidance line inside the rendered `[Character Voices]` block (§8.3), which already reaches FAITH through `{{background_section}}`. The shipped template is left byte-identical, for three verified reasons:

1. **Condition 6 is otherwise unsatisfiable.** `fill()` is pure substitution with no conditional (`pipeline.py:274-302`), and `_load_template` falls through to the shipped copy for every project without a customization — so ANY edit changes the FAITH prompt bytes with the feature off.
2. **A new task would make the sheet verdict-bearing.** The template says twice that "tasks 1-4 alone decide the verdict" and that severity never constrains it. Adding task 5 would let a model-written, unverified sheet entry fail chapters and drive the PATCH ladder — the opposite of advisory.
3. **The severity §5.2.4 asks for already ships.** `"major"` already covers "a wrong pronoun or speaker, or a register break on a specific line", and task 1 already covers register shifts. Only the pointer to the block is new, and it travels with the evidence — the same pattern `glossary.render_contextual` uses for a term's CONTEXT.

Consequences: no `tasks 1-4` renumbering, the `"issues": [` probe is untouched, `faithfulness.md` needs NO `.history.json` revision, and a project with a customized `faithfulness.md` gets the guidance too (the template-edit approach would have split coverage between projects).

### 8.8 `scripts/migrations/v021.py`

- `VERSION = 21`; `DESCRIPTION` names EVERY effect, per the `common.py` contract and the v007 precedent: the new `characters.json`, the new `characters` job, the two new templates, and the config rewrite that drops an inherited `providers.characters`.
- Creates `characters.json` with the empty sheet when missing and reports `[ok] characters: created characters.json (empty sheet)`; leaves an existing file untouched and says so; `dry_run` reports and writes nothing.
- Applies §8.2's exactly-equal **deletion** and reports it; `dry_run` reports without writing.
- Returns its lines + `common.sync_templates(project_dir, templates_src, dry_run, force, confirm)`.
- Does NOT materialize `contextual_characters_cap`, `characters_enabled` or `max_character_updates` — `tests/test_migrate.py:242-245` fails if a DEFAULTS key is left on disk at its default.
- `.history.json`: **APPEND** the new sha256 to each name's revision list, never replace it — `v017` relies on the prior revisions to recognise a project's stale copy as an unmodified leftover. Only `character_extract.md` and `consensus_characters.md` are added (§8.7 leaves `faithfulness.md` alone).
- Idempotent: a second run writes nothing and repeats only the report lines.

## 9. Phases (each lands independently; one dynamic audit round each)

**P1 — data layer.** `lib/characters.py` (§8.6), `project.paths()["characters"]`, `tests/test_characters.py` (unit), and the `file-formats.md` schema section plus layout row. Nothing imports the module yet. The copy-on-snapshot / replace-on-update invariant and the `save_diff` precedence rules are unit-proven HERE, before any pipeline exists to hide them.

**P2 — job, init, migration, templates.** `config.py` (three DEFAULTS keys, `PROVIDER_JOBS`/`PROVIDER_DEFAULTS`, both inheritance maps and their two branches), `cmd_init` (create/preserve/reset, the `existing_state` predicate, the `--api-base` exception AND its console line), `v021.py`, `character_extract.md`, `consensus_characters.md`, `.history.json`, the four example overlays, the P2 test updates in §10 (including `test_migrate.py` 1i/1j2), and the §11 mirrors these make stale.

**P3 — pipeline.** §8.3, §8.4, §8.5's schema, `tests/test_characters_flow.py`, every chapter-driving suite listed in §10, and the §11 mirrors these make stale. §8.7 is a NO-OP — `faithfulness.md` is not edited. The final round audits the whole branch diff against the base.

## 10. Test surface

New: `tests/test_characters.py` (unit — longest-first matching, cap ranking, merge rules, voice truncation, snapshot/save_diff, both renderers, malformed-file policy); `tests/test_characters_flow.py` (integration — injection into the three prompts, one extraction call end to end through `pipeline.run_chapter` with a fake `pipeline._chat`, concurrent-edit safety, advisory failure, off-means-off).

Existing, updated in the phase that breaks them:

- P2: `tests/test_migrate.py` (head 20 -> 21 at :1428-1432; a `v021` case modelled on `case_20_v018` at :2198-2299; a `13y`-style filename check; **1i at :253, 1j2 at :259 and 9l at :1001-1004 exempt the inheriting `characters` job** — 1j2's generator otherwise raises `KeyError` before `check()` runs and aborts the suite without its summary line; 9b at :937 is a direct v007 call and needs no change); `tests/test_provider_arrays.py` (nothing to change while `characters` precedes `consensus` and its defaults equal glossary's key-for-key — the derived checks then cover it, including the global-block identity check at :445); `tests/test_sync_config.py` (:737-738 example overlays, :293-295 endpoint-line count, :386-389 inherited endpoint); `tests/test_verify.py` (:1053-1078 job registry, per-job arbitration template incl. both placeholders, digest); `tests/test_init_reset.py` (:68-72, the three literal console strings, which now name the sheet); `tests/test_bom_tolerance.py` and `tests/test_config_coerce.py` only if they fail.
- P3: `tests/test_pipeline_log_events.py` (the derived stage list gains the stage and its fake returns `{}`, so the advisory path must hold); `tests/test_patch_flow.py` (:354-357 call sequence, :360-363 stage sequence); `tests/test_retry_feedback.py` (:266-271, seven calls become eight); `tests/test_cleanup_flow.py`, `tests/test_glossary_concurrent_edit.py`, `tests/test_overbind_autofix.py`, `tests/test_verify_cascade.py` (fakes that raise on an unroutable prompt gain a `job == "characters"` branch); `tests/test_speech_gate.py`, `tests/test_glossary_count.py`, `tests/test_neighbor_context.py`, `tests/test_chunking.py` (fakes that fall through to the translation shape).
- **Every prompt-sniffing fake routes on `job` FIRST**, before any substring test, because the injected block carries model-authored text that can contain a sniff token (§8.5). The sniffing sites verified by the P1 lens: `test_cleanup_flow.py:129-151`, `test_retry_feedback.py:103-113`, `test_chunking.py:113-139`, `test_glossary_concurrent_edit.py:93-111`.
- The integration suite must cover a **MULTI-PART** chapter, so TRANSLATE's continuity branch is exercised and not only the first-part branch (§0.1 says "every part").
- Verified NOT to break, so they need no edit: `test_ping.py`, `test_retry_lazy_clear.py`, `test_main_exit_codes.py`, `test_log_routing.py` (all stub `run_chapter` or assert no job count), `test_sync.py`, `mock_server.py`.
- Rules: a suite must print `N passed, M failed`; **NEW** unit files carry no module docstring and no prose comments, the new integration suite may carry one; the rule does NOT license deleting an existing suite's docstring (`test_glossary_count.py`, `test_cleanup_flow.py` keep theirs); `tests/run_all.py` runs suites with the parent interpreter, so only its dependencies are importable.

## 11. Doc surface (same commit as the code that makes each stale)

- `references/file-formats.md` — the layout row (:22-26); a `## characters.json` section modelled on `## story_state.json` (:1570-1616), including the malformed-file policy AND the per-entry sanitization; `contextual_characters_cap` beside `contextual_glossary_cap` (:326), `max_character_updates` beside the other caps, and `characters_enabled` in the boolean group (:312-316); a `characters` row in the `providers` block (:297-306); `characters` in the `consensus_<job>` list (:419-422) and in the fan-out refusal list (:438-446); the inheritance and arbitrator rules, INCLUDING the `characters -> glossary` exception and the `--api-base` exception; a `v021` paragraph in § Migrations (:1170-1540) naming the config deletion and the 1i/1j2 consequence; rows for both new templates (:2585-2608) — `faithfulness.md` is NOT edited, so its row and hash are untouched; the draft-state `stage` enum (:2302-2303); the call bound (:2457-2470); the response schema (:2710); the `[Background Information]` frame description (:2664), naming the block's guidance line.
- `SKILL.md` — the init file list (:78-80) and the preserve/reset console lines (:101-108); the stage list (insert after :440, renumber :441 and :462); the multi-model enumeration (:479-482); a "Character voices" operating note beside the recap note (:512-523); the frame parenthetical (:642-644); the provider-job list (:647); **the inheritance sentence at :662-664** ("An omitted job inherits the translator's whole array element-wise"), which the new exception makes false; the arbitration-file list (:706-712); cost/cadence 5 -> 6 (:980, :1002-1006), stating that the characters job's fan-out width follows GLOSSARY's, not the translator's, so the multiplier is per job; the migration tail (:871-876).
- `README.md` — the init list and reset/preserve lines (:69, :76-82); the stage arrow list (:279); the recap sentence (:267-277); the provider list (:872); the migration narrative head (:116-147).
- `config.local.EXAMPLES.md` — a routing row (:362-369) that documents the INHERITANCE (`characters` follows `glossary` unless authored, per §3.1) rather than prescribing a model, so no routing decision is made here that the maintainer has not already made; and **replace the two stale COUNTS with the RULE** — ":430"'s "7 as of v018" and ":483-485"'s "all seven jobs" become "every job in `CONSENSUS_JOBS`" / "every job in `PROVIDER_JOBS`". This follows the maintainer's own recorded decision (`archive/AUDIT-2026-10-11-v2-overlay.md:902-904`: "the count is not the point, the rule is") and absorbs the pre-existing off-by-one. The inheritance sentence at :483-485 also gains the `characters` exception.
- `references/maintenance.md` — unchanged: no maintenance command is added. `references/cli.md` — unchanged: no subcommand or flag is added, and `tests/test_cli_doc.py` regenerates it from the parser.
- Pre-existing drift found while mapping the mirrors (`verify` missing from two job lists, `consensus_verify.md` missing from one, no `v019` migration entry, README calling v014 "the newest step") is out of scope: it is recorded in the ledger, not fixed here.

## 12. Recorded decisions

- **v021 ships.** `characters.json` is a new project-owned file, which is the migration trigger in `AGENTS.md`; the same step carries the `.history.json` revisions, which `AGENTS.md` also makes migration-grade.
- **`characters` is a first-class job**, not a read-time alias: a job outside `PROVIDER_JOBS` would skip the load-time `base_url` and `protocol` refusals every other job gets, and would not appear in `sync-config`, `ping` or the run ledger.
- **`recap.md` is untouched** (§7).
- **No maintenance command and no retroactive backfill**: §1's non-goals stand.
- **The orchestrator UI is a separate stage** after this branch is merged. It lives in another repository with its own gates (`bun run check`, vitest, playwright) and its own uncommitted PATCH-parity work, so it is not a phase of this loop.

### 12.1 Decisions added by the P1 audit (2026-12-10, six lenses)

- **The stage's error guard is `except client.LLMFatal: raise`, not `except PipelineError: raise`.** A shipped-template typo or a TERMINAL consensus failure must not cost a chapter for an advisory sheet. The repo sanctions caller-side discretion over a consensus failure (`consensus.py` docstring; PATCH already uses it), and the permanent-refusal channel `errors.py` protects is preserved. The goal prose is narrowed to match (§0).
- **`faithfulness.md` is NOT edited**; reviewer awareness travels as one non-verdict-bearing line inside the rendered block (§8.7). This is a deliberate deviation from §5.2.4's named file, forced by condition 6 and by the advisory goal, and it delivers the same intent with wider coverage. The shipped `"major"` definition already covers wrong pronoun/speaker and register breaks.
- **v021 DELETES an inherited `providers.characters`, and `test_migrate.py` 1i/1j2 are updated to exempt it.** This is a deliberate change to a repo invariant ("every provider job is named on disk after a full chain walk"), which ceases to be true by design for the one job that inherits another job rather than the translator. Only deletion restores the inheritance; a rewrite freezes the job.
- **Concurrent-edit precedence: a manual edit wins even over an entry the stage touched**, with one `[warn]`. Stronger than the glossary precedent, and it closes the verbatim-re-emit data loss.
- **`snapshot` copies and `apply_updates` replaces dicts.** Stated explicitly because the glossary pattern the plan mirrors is safe only by accident of `upsert`'s replacement semantics.
- **`name` is optional in the schema**, pinned only on an exact glossary `source` match. Requiring it forces invented English names and makes the per-row skip unreachable on enforcing providers.
- **A mid-flight deletion is not an empty sheet**: `save_diff` writes nothing when the file vanished but the snapshot was non-empty.
- **Counts become rules in the docs**, per the maintainer's recorded v2-overlay decision, rather than bumping 7 to 8.
- **Accepted limitation, not a defect:** aliases are unioned forever with no retirement command (§1's non-goals stand), so a stale alias can over-match. Hand-editing `characters.json` is the correction path, and the precedence rule above makes that edit permanent.