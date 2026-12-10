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
> touch. The feature is advisory: it never fails a chapter, and a project that turns
> it off behaves exactly as it did before it existed.

**Success condition (decidable):**

1. **Contextual injection.** Given a sheet of N characters and a chapter whose source
   mentions k of them (by `source` or any `alias`), the TRANSLATE prompt (every part),
   the FAITH prompt and the PATCH prompt each carry a `[Character Voices]` block
   listing exactly those k characters — ranked by occurrence count, then by
   `last_updated_chapter` recency, then by `source`, capped at
   `contextual_characters_cap` — and no other prompt carries it. With no matching
   character the block is absent and the prompt bytes are unchanged.
2. **Longest-first matching.** A character whose alias is a substring of another
   character's `source` is credited only for the longer string's occurrences, exactly
   as `glossary.contextual` does: one cross-entry longest-first alternation, each
   character credited at most once per occurrence.
3. **Incremental extraction.** After FAITH accepts a chapter, exactly one
   `characters`-job call runs. Its proposals merge by `source`: `aliases` union
   (order-preserving, deduped); `pronouns` set only when non-empty and never
   downgrading a known pronoun to `"unknown"`; `voice` replaced only by a non-empty
   value and truncated to 160 characters; `address_forms` merged per target;
   `first_seen_chapter` preserved; `last_updated_chapter` stamped; `name` forced to
   the glossary's `translation` when `glossary.find` pins that source. A row that is
   not an object with non-empty string `source` and `name`, or that carries a
   malformed optional field, is skipped with one `[warn]` line and the other rows
   still land. `{"updates": []}` writes nothing.
4. **Concurrent-edit safety.** An edit made to `characters.json` while a chapter is in
   flight — to an entry the stage did not modify — survives the stage's write; the
   stage's own changes still land; an entry the stage did not touch keeps the file's
   value. This mirrors `pipeline._save_glossary_changes` and is proven the same way
   (`tests/test_glossary_concurrent_edit.py`).
5. **Advisory.** A malformed response, a non-`PipelineError` exception, or an
   unreadable `characters.json` never fails a chapter: it still reaches `translated`,
   one `[warn]` line names the cause, and an unreadable file is left byte-identical
   (no model call is spent on a result that cannot be persisted).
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
9. **Project data shape.** `init` creates an empty `characters.json`, `init --force`
   resets it, a re-`init` without `--force` preserves it, and `migrate` (v021) creates
   it for an existing project while leaving one that already exists untouched.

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

## 8. Design

### 8.1 Data model (`characters.json`)

§2's schema, unchanged. Storage rules:

- `project.paths(project_dir)["characters"] = project_dir / "characters.json"`.
- Read with `utf-8-sig`; write with `project.atomic_write_text(..., newline="\n")`, `ensure_ascii=False, indent=2`, one trailing newline — the `glossary.save` / `story.save_state` conventions.
- `read(project_dir) -> tuple[dict, str | None]`: a missing file gives (empty sheet, None); an unreadable or wrong-shaped file gives (empty sheet, a short reason) and prints NOTHING, so the caller owns the console line and its chapter tag.
- The stage never deletes a character, so `save_diff` has no removal branch.

### 8.2 The `characters` provider job

- `config.PROVIDER_JOBS` gains `"characters"` immediately BEFORE `"consensus"` — `tests/test_provider_arrays.py:51` and `tests/test_verify.py:1057` pin `PROVIDER_JOBS[-1] == "consensus"`. `CONSENSUS_JOBS` is derived, so `consensus_characters` becomes a legal arbitrator key and the job joins the fan-out refusal check.
- `PROVIDER_DEFAULTS["characters"] = {"model": None, "temperature": 0.2, "max_tokens": DEFAULT_MAX_TOKENS, "thinking": False}` — glossary's shape.
- `JOB_INHERITANCE = {"characters": "glossary"}`: in `_normalize_providers`, a `characters` authored in no layer takes `_provider_blocks(providers, "glossary")`, and the translator's list when glossary is unauthored too. Every other job keeps translator-inheritance.
- `ARBITRATOR_INHERITANCE = {"characters": "glossary"}`: `consensus_provider(cfg, "characters")` returns the authored `providers.consensus_characters` block, else `consensus_provider(cfg, "glossary")` (so `consensus_glossary`, else the global `consensus`).
- `cmd_init --api-base` authors every job in `PROVIDER_JOBS` EXCEPT `characters`, so a fresh project keeps the inheritance instead of pinning the job to the endpoint's default model. The reason belongs in the function's docstring and in `file-formats.md`, never in a comment.
- v021 strips a `providers.characters` whose blocks are EXACTLY equal — same key set, equal values, same order and length — to the raw `providers.glossary` blocks (or to `providers.translator` when glossary is absent). A pre-v016 project has such a block written by `common.materialize_config`, and v016 cannot strip it because it is not default-valued; left in place it would freeze the job's models while `providers.glossary` moved on. A block that differs in any key is authored and is left alone.

### 8.3 Injection

- The sheet is read ONCE per chapter, next to `g = glossary.load(project_dir)`, and `characters.contextual(...)` runs per attempt next to `glossary.contextual(...)` (`pipeline.py:2258`), over `body_for_counts`.
- `render_section(matched)` is appended as the LAST part of `background_section(...)` at exactly three sites: TRANSLATE's `chunk_background` (first-part branch and continuity branch), FAITH's `faith_extra["background_section"]`, and PATCH's `background_section`. `build_ctx`'s default (GLOSSARY_EXPAND, TN_GENERATE) does NOT carry it.
- Both are gated on `_cfg_value(cfg, "characters_enabled")`; when false the sheet is never read.
- Rendering: the header `[Character Voices]`, then one line per character — `- {name} ({source} / {alias} ..., {pronouns}): {voice}` plus ` Address: {target} -> {form}; ...` when `address_forms` is non-empty. An empty or `"unknown"` `pronouns` drops the pronoun clause, an empty `voice` drops the voice clause, an empty `name` falls back to `source`. No timestamps, no counts.

### 8.4 The CHARACTER_UPDATE stage

- `STAGES` gains `"CHARACTER_UPDATE"` between `GLOSSARY_EXPAND` and `TN_GENERATE`; `_STAGE_IDX` follows; `STATE_VERSION` stays 2 (a draft saved at an earlier stage resumes into it; one saved at `TN_GENERATE` or later never runs it).
- Guard: `if failed_stage is None and start_idx <= _STAGE_IDX["CHARACTER_UPDATE"] and _cfg_value(cfg, "characters_enabled")`. When disabled the stage is NOT entered — no `stage_enter`, no console line, no `stages_run` entry, no model call (success condition 6).
- When the sheet was unreadable the stage is entered and exits without a model call (success condition 5).
- Body, mirroring GLOSSARY_EXPAND: `before = characters.snapshot(data)`; `stage_enter("CHARACTER_UPDATE")`; `advance("CHARACTER_UPDATE")`; `tpl = _load_template(templates_dir, "character_extract.md")`; `prompt = fill(tpl, build_ctx(lines, extra={"known_characters": characters.render_known(matched)}), "character_extract.md")`; `resp = _chat(project_dir, cfg, "characters", prompt, json_schema=CHARACTER_UPDATE_SCHEMA, chapter=file)`; `client.extract_json`; validate that `updates` is a list; `data, modified, skipped = characters.apply_updates(data, updates, file, g)`; `log_result("character_update", proposed=len(updates), applied=sorted(modified), skipped=skipped)`; `except PipelineError: raise`; `except Exception as exc:` one `[warn]` line and continue; `finally: characters.save_diff(project_dir, data, before)`; `stage_exit`.
- Console: `{tag} [ok] characters: N updated (src1, src2)` only when N > 0; `{tag} [warn] skipped character update: {reason}` per malformed row; `{tag} [warn] character extraction failed - continuing: {type}: {msg}` on any non-`PipelineError` failure. No new marker kind: `[ok]` and `[warn]` only.

### 8.5 Prompt and schema

- `assets/templates/character_extract.md` placeholders: `source_lang`, `target_lang`, `chapter_title`, `source_lines`, `translation_lines`, `known_characters`. It states: emit only a character not already listed, or a material update (newly revealed pronouns, a new alias, a changed address form, a changed register); return `{"updates": []}` when nothing changed; never invent pronouns — use `"unknown"`; `voice` is one clause of at most 160 characters.
- It must NOT contain any token the existing fake providers route on: `"verdict"`, `"terms"`, `"notes"`, `"note"`, `"recap"`, `### Source Data`, `Flagged Terms`. Its final line must contain the literal `"updates"`. Test fakes route on `job == "characters"`, never on prompt text.
- `known_characters` is a JSON array (`ensure_ascii=False`) of the matched entries' `source`, `aliases`, `name`, `pronouns`, `voice`, `address_forms` — the same capped set the prompts receive.
- `CHARACTER_UPDATE_SCHEMA` is §5.1's, plus `"additionalProperties": false` on the root object and on each item (the 1A finding F18).
- `assets/templates/consensus_characters.md` arbitrates a characters fan-out on evidence: a candidate that invents a pronoun or an address form the chapter does not show loses to one that does not.

### 8.6 `lib/characters.py`

Docstrings only, no prose comments (`AGENTS.md`).

- `empty() -> dict` — `{"version": 1, "characters": []}`.
- `read(project_dir) -> tuple[dict, str | None]` — §8.1.
- `save(project_dir, data) -> None`.
- `snapshot(data) -> dict[str, dict]` — keyed by `source`, the `_glossary_terms_snapshot` shape.
- `contextual(data, body, cap) -> list[tuple[dict, int]]` — matching is delegated to `glossary.contextual` over an adapted view (each character's `aliases` as `variants`), called with the whole population so the ranking can be applied here: `(-count, -recency, source)`, where recency is the numeric part of `last_updated_chapter` when it matches `project.CHAPTER_RE` and 0 otherwise, then `[:cap]`.
- `render_section(matched) -> str` and `render_known(matched) -> str` — §8.3 and §8.5; `""` for an empty list.
- `apply_updates(data, updates, chapter_name, glossary=None) -> tuple[dict, set[str], list[str]]` — (data, modified sources, skip reasons). §0.3's merge rules; `glossary` is the chapter's in-memory glossary, used only to pin `name`.
- `save_diff(project_dir, data, before) -> None` — re-read the file; on an unreadable reason print one `[warn]` and write nothing; otherwise carry only the entries whose `source` is in `data` and whose value differs from `before` onto the fresh copy, then save. An entry the stage did not change keeps the file's value.

### 8.7 `assets/templates/faithfulness.md`

One added task under `[Translation Tasks]`: when the `[Character Voices]` block is present, a pronoun that contradicts a character's recorded pronouns or a speaker whose register contradicts their recorded voice is a `major` defect anchored to its line (`register` for a register contradiction, `distortion` for a pronoun); when the block is absent the check does not apply. Both `tasks 1-4` references become `tasks 1-5`. The `"issues": [` probe that detects the anchored schema must keep matching.

### 8.8 `scripts/migrations/v021.py`

- `VERSION = 21`; `DESCRIPTION` one line naming the new file and the new job.
- Creates `characters.json` with the empty sheet when missing and reports `[ok] characters: created characters.json (empty sheet)`; leaves an existing file untouched and says so; `dry_run` reports and writes nothing.
- Applies §8.2's exactly-equal strip and reports it; `dry_run` reports without writing.
- Returns its lines + `common.sync_templates(project_dir, templates_src, dry_run, force, confirm)`.
- Does NOT materialize `contextual_characters_cap` or `characters_enabled` — `tests/test_migrate.py:242-245` fails if a DEFAULTS key is left on disk at its default.
- Idempotent: a second run writes nothing and repeats only the report lines.

## 9. Phases (each lands independently; one dynamic audit round each)

**P1 — data layer.** `lib/characters.py` (§8.6), `project.paths()["characters"]`, `tests/test_characters.py` (unit), and the `file-formats.md` schema section plus layout row. Nothing imports the module yet.

**P2 — job, init, migration, templates.** `config.py` (DEFAULTS keys, `PROVIDER_JOBS`/`PROVIDER_DEFAULTS`, both inheritance maps and their two branches), `cmd_init` (create/preserve/reset plus the `--api-base` exception), `v021.py`, `character_extract.md`, `consensus_characters.md`, `.history.json`, the four example overlays, the P2 test updates in §10, and the §11 mirrors these make stale.

**P3 — pipeline.** §8.3, §8.4, §8.5's schema, §8.7, `tests/test_characters_flow.py`, every chapter-driving suite listed in §10, and the §11 mirrors these make stale. The final round audits the whole branch diff against the base.

## 10. Test surface

New: `tests/test_characters.py` (unit — longest-first matching, cap ranking, merge rules, voice truncation, snapshot/save_diff, both renderers, malformed-file policy); `tests/test_characters_flow.py` (integration — injection into the three prompts, one extraction call end to end through `pipeline.run_chapter` with a fake `pipeline._chat`, concurrent-edit safety, advisory failure, off-means-off).

Existing, updated in the phase that breaks them:

- P2: `tests/test_migrate.py` (head 20 -> 21 at :1428-1432; a `v021` case modelled on `case_20_v018` at :2198-2299; a `13y`-style filename check); `tests/test_provider_arrays.py` (nothing to change while `characters` precedes `consensus` — the derived checks then cover it); `tests/test_sync_config.py` (:737-738 example overlays, :293-295 endpoint-line count, :386-389 inherited endpoint); `tests/test_verify.py` (:1053-1078 job registry, per-job arbitration template, digest); `tests/test_init_reset.py` (:68-72, the three literal console strings); `tests/test_bom_tolerance.py` and `tests/test_config_coerce.py` only if they fail.
- P3: `tests/test_pipeline_log_events.py` (the derived stage list gains the stage and its fake returns `{}`, so the advisory path must hold); `tests/test_patch_flow.py` (:354-357 call sequence, :360-363 stage sequence); `tests/test_retry_feedback.py` (:266-271, seven calls become eight); `tests/test_cleanup_flow.py`, `tests/test_glossary_concurrent_edit.py`, `tests/test_overbind_autofix.py`, `tests/test_verify_cascade.py` (fakes that raise on an unroutable prompt gain a `job == "characters"` branch); `tests/test_speech_gate.py`, `tests/test_glossary_count.py`, `tests/test_neighbor_context.py`, `tests/test_chunking.py` (fakes that fall through to the translation shape).
- Rules: a suite must print `N passed, M failed`; unit files carry no module docstring and no prose comments, the integration suite may carry one; `tests/run_all.py` runs suites with the parent interpreter, so only its dependencies are importable.

## 11. Doc surface (same commit as the code that makes each stale)

- `references/file-formats.md` — the layout row (:22-26); a `## characters.json` section modelled on `## story_state.json` (:1570-1616), including the malformed-file policy; `contextual_characters_cap` beside `contextual_glossary_cap` (:326) and `characters_enabled` in the boolean group (:312-316); a `characters` row in the `providers` block (:297-306); `characters` in the `consensus_<job>` list (:419-422) and in the fan-out refusal list (:438-446); the inheritance and arbitrator rules; a `v021` paragraph in § Migrations (:1170-1540); rows for both new templates (:2585-2608); the draft-state `stage` enum (:2302-2303); the call bound (:2457-2470); the response schema (:2710); the `[Background Information]` frame description (:2664).
- `SKILL.md` — the init file list (:78-80) and the preserve/reset console lines (:101-108); the stage list (insert after :440, renumber :441 and :462); the multi-model enumeration (:479-482); a "Character voices" operating note beside the recap note (:512-523); the frame parenthetical (:642-644); the provider-job list (:647); the arbitration-file list (:706-712); cost/cadence 5 -> 6 (:980, :1002-1006); the migration tail (:871-876).
- `README.md` — the init list and reset/preserve lines (:69, :76-82); the stage arrow list (:279); the recap sentence (:267-277); the provider list (:872); the migration narrative head (:116-147).
- `config.local.EXAMPLES.md` — a routing row (:362-369) and the `CONSENSUS_JOBS` count 7 -> 8 (:430).
- `references/maintenance.md` — unchanged: no maintenance command is added. `references/cli.md` — unchanged: no subcommand or flag is added, and `tests/test_cli_doc.py` regenerates it from the parser.
- Pre-existing drift found while mapping the mirrors (`verify` missing from two job lists, `consensus_verify.md` missing from one, no `v019` migration entry, README calling v014 "the newest step") is out of scope: it is recorded in the ledger, not fixed here.

## 12. Recorded decisions

- **v021 ships.** `characters.json` is a new project-owned file, which is the migration trigger in `AGENTS.md`; the same step carries the `.history.json` revisions, which `AGENTS.md` also makes migration-grade.
- **`characters` is a first-class job**, not a read-time alias: a job outside `PROVIDER_JOBS` would skip the load-time `base_url` and `protocol` refusals every other job gets, and would not appear in `sync-config`, `ping` or the run ledger.
- **`recap.md` is untouched** (§7).
- **No maintenance command and no retroactive backfill**: §1's non-goals stand.
- **The orchestrator UI is a separate stage** after this branch is merged. It lives in another repository with its own gates (`bun run check`, vitest, playwright) and its own uncommitted PATCH-parity work, so it is not a phase of this loop.