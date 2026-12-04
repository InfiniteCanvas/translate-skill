# PLAN: Contextual Character & Voice Sheet (Phase 2 / 1B)

- **Date:** 2026-12-04
- **Scope:** Introduce a project-owned `characters.json` storing long-range character identity (aliases, pronouns, speech register/voice, and pairwise address forms), populated incrementally per chapter and injected contextually into `TRANSLATE`, `PATCH`, and `FAITH`.
- **Migration required:** **Yes (`scripts/migrations/v021.py`).** Introduces a new project-owned file (`characters.json`) and new shipped prompt template(s).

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