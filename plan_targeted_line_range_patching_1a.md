# PLAN: Targeted Line-Range Patching (Phase 1 / 1A)

- **Date:** 2026-12-04
- **Scope:** Replace blind full-chapter re-translation on isolated `FAITH` failures with a bounded, line-range `PATCH` pass that re-translates only flagged lines (with read-only surrounding context) and re-runs `VALIDATE -> BALANCE -> FAITH`.
- **Migration required:** **No.** Touches only shipped prompt templates, `config.DEFAULTS`, and transient draft state (`draft/<stem>.state.json`).

---

## 1. Goals & Non-Goals

### Goals
1. Extend `FAITH` output (`VERDICT_SCHEMA`) to emit structured, 1-based line-anchored `issues` alongside existing `reasons`.
2. Add a targeted `PATCH` path in `_run_chapter` when `FAITH` fails on isolated lines (`<= patch_max_fraction` of non-empty lines) and no systemic or overbind-triggered condition applies.
3. Splice patched lines into `state["lines"]`, persist updated `draft/<stem>.md` and `draft/<stem>.lines.json`, and resume verification at `VALIDATE` (`VALIDATE -> BALANCE -> FAITH`).
4. Bound patch attempts per chapter (`patch_max_attempts`) and fall back cleanly to the existing full-chapter `TRANSLATE` retry path if patching fails or does not clear `FAITH`.
5. Remain 100% model-agnostic (works with GLM-5.3-Flash, MiniMax M3.1 Flash, DeepSeek-V4.1-Flash, and narrow-context models like Hy-MT3).

### Non-Goals
- No project-format version bump or migration script (`v021` is reserved for Phase 2 / `characters.json`).
- No new required provider key in `config.local.json` (`PATCH` reuses `providers.translator` and `providers.consensus_translator`).
- No change to `VALIDATE` or `BALANCE` failure routing (those continue to use their existing repair/retry paths).

---

## 2. Config & Schema Changes

### 2.1 `novel-translator/scripts/lib/config.py`
Add to `DEFAULTS`:
```python
"patch_max_fraction": 0.15,
"patch_context_window": 3,
"patch_max_attempts": 2,
```
- `patch_max_fraction` (`float`, `0.0`–`1.0`): Maximum ratio of flagged non-empty lines to total non-empty lines eligible for targeted patching. Setting `0.0` disables patching and forces full-chapter retries.
- `patch_context_window` (`int`, `>= 0`): Number of read-only surrounding `(source, translation)` lines included on each side of a flagged line. Overlapping or adjacent windows merge into a single contiguous span.
- `patch_max_attempts` (`int`, `>= 0`): Maximum targeted patch attempts per chapter before escalating to full-chapter `TRANSLATE` retry.

### 2.2 `VERDICT_SCHEMA` (`novel-translator/scripts/lib/pipeline.py`)
Extend `VERDICT_SCHEMA` while keeping `verdict` and `reasons` backwards-compatible:
```json
{
  "type": "object",
  "required": ["verdict", "reasons", "issues"],
  "properties": {
    "verdict": { "type": "string", "enum": ["SUCCESS", "FAILURE"] },
    "reasons": { "type": "array", "items": { "type": "string" } },
    "issues": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["line", "severity", "category", "reason"],
        "properties": {
          "line": { "type": "integer", "minimum": 0 },
          "severity": { "type": "string", "enum": ["critical", "major", "minor"] },
          "category": {
            "type": "string",
            "enum": [
              "omission",
              "distortion",
              "terminology",
              "register",
              "untranslated",
              "alignment"
            ]
          },
          "reason": { "type": "string" }
        }
      }
    }
  }
}
```
- `line == 0` denotes a chapter-wide / systemic issue (e.g., wrong narrative register, broken title, pervasive tone drift) and **disqualifies** targeted patching.
- On `verdict == "SUCCESS"`, `issues` is `[]` (or contains only `minor` advisory items that do not trigger retry).

### 2.3 `PATCH_SCHEMA` (`novel-translator/scripts/lib/pipeline.py`)
```json
{
  "type": "object",
  "required": ["lines"],
  "properties": {
    "lines": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["i", "t"],
        "properties": {
          "i": { "type": "integer", "minimum": 1 },
          "t": { "type": "string" }
        }
      }
    }
  }
}
```
- Output must contain **only** the requested target line indices (`i`), in exact 1-to-1 correspondence. Missing, duplicate, or out-of-scope indices fail patch validation and escalate.

---

## 3. Prompt Templates

### 3.1 `novel-translator/assets/templates/faithfulness.md`
- Instruct the reviewer that every `FAILURE` verdict **must** populate `issues` with 1-based `line` numbers matching the numbered draft lines.
- Reserve `line: 0` strictly for chapter-wide/systemic issues.
- Clarify severity levels:
  - `critical`: omitted clause/sentence, inverted meaning, untranslated CJK, hallucinated content, or broken line alignment.
  - `major`: wrong glossary term, wrong pronoun/speaker attribution, or clear tone/register break on a specific line.
  - `minor`: stylistic preference (must not cause `FAILURE` on its own).

### 3.2 `novel-translator/assets/templates/consensus_reviewer.md`
- Instruct the arbitrator to merge and deduplicate grounded `issues` across reviewer candidates, preserving exact 1-based line numbers and keeping `line: 0` only when systemic consensus exists.

### 3.3 New: `novel-translator/assets/templates/translation_patch.md`
- Static rules at the top (prompt-cache friendly):
  - Re-translate **only** the lines marked `[FIX]`.
  - Lines marked `[CTX]` are read-only context for continuity, pronouns, and dialogue flow—do **not** emit them in the JSON output.
  - Honor the contextual glossary and fix every listed issue for each `[FIX]` line.
  - Return strict JSON matching `PATCH_SCHEMA`: `{"lines": [{"i": <int>, "t": "<string>"}]}`.
- Dynamic sections at the bottom:
  - `{{style}}` / `{{background}}`
  - `{{glossary}}` (contextual glossary filtered to the flagged source lines + context windows)
  - `{{issues_block}}` (structured list of flagged lines and reviewer reasons)
  - `{{windows_block}}` (merged spans showing `[CTX]` and `[FIX]` paired `(source, current_translation)` lines)

---

## 4. Pipeline & Routing Logic (`novel-translator/scripts/lib/pipeline.py`)

### 4.1 Eligibility Helper: `_select_patch_targets(verdict, src_lines, cfg, overbind_retired, patch_attempts)`
Returns a sorted list of 1-based line indices to patch, or `None` (triggering full-chapter retry):
1. Return `None` if `cfg["patch_max_fraction"] <= 0` or `patch_attempts >= cfg["patch_max_attempts"]`.
2. Return `None` if `overbind_retired` is `True` (a retired glossary term affects the entire chapter).
3. Extract `actionable = [it for it in verdict.get("issues", []) if it.get("severity") in ("critical", "major")]`.
4. Return `None` if `not actionable` or any item has `line == 0`.
5. Collect unique valid 1-based indices `targets` within `1..len(src_lines)` (ignoring empty source lines; if any flagged index is out of range, return `None`).
6. Compute `non_empty = sum(1 for s in src_lines if s.strip())`. Return `None` if `non_empty == 0` or `len(targets) / non_empty > cfg["patch_max_fraction"]`.
7. Return `sorted(targets)`.

### 4.2 Window Builder: `_build_patch_windows(src_lines, cur_lines, targets, window)`
- For each `idx` in `targets`, create `[max(1, idx - window), min(len(src_lines), idx + window)]`.
- Merge overlapping or contiguous intervals (`next_start <= prev_end + 1`).
- Render each span with explicit `[CTX]` / `[FIX]` markers so the model sees exact local dialogue and pronoun flow.

### 4.3 Patch Execution & Re-Verification (`_run_patch` + `_run_chapter`)
1. Call `providers.translator` (with `consensus_translator` if consensus is enabled for `translator`) using `translation_patch.md` and `PATCH_SCHEMA`.
2. Validate returned `lines`:
   - Exact set equality: `{item["i"] for item in resp["lines"]} == set(targets)`.
   - Non-empty translations for non-empty source lines.
3. On validation pass:
   - Splice updated strings into `state["lines"]`.
   - Increment `state["patch_attempts"] = state.get("patch_attempts", 0) + 1`.
   - Rewrite `draft/<stem>.md` and `draft/<stem>.lines.json`, persist `state.json`.
   - Emit structured log event `patch_applied` (`chapter`, `attempt`, `target_lines`, `fraction`).
   - Jump `start_idx` directly to `STAGES.index("VALIDATE")` so `VALIDATE -> BALANCE -> FAITH` verify the patched draft.
4. On validation failure or exhausted `patch_attempts`:
   - Emit structured log event `patch_escalated` (`chapter`, `reason`).
   - Reset `state["patch_attempts"] = 0` and fall through to the existing full-chapter `TRANSLATE` retry path with `retry_feedback`.

---

## 5. Logging, Docs & Tests

### 5.1 Logging (`logger.py` / `logdashboard.py` / `logreport.py`)
- Record `patch_applied` and `patch_escalated` events in the JSONL call ledger so the HTML dashboard shows patch hit-rate vs. full-chapter retries.

### 5.2 Documentation Mirrors (same commit, per `AGENTS.md`)
- `novel-translator/references/file-formats.md`: Document `patch_max_fraction`, `patch_context_window`, `patch_max_attempts`, extended `VERDICT_SCHEMA`, `PATCH_SCHEMA`, and `translation_patch.md`.
- `novel-translator/SKILL.md` & `novel-translator/README.md`: Document targeted line-range patching in the stage flow and retry behavior sections.

### 5.3 Tests (`tests/test_patch.py`)
- `_select_patch_targets`:
  - Eligible single-line and multi-line `critical`/`major` failures.
  - Disqualified when `line == 0` (systemic), `overbind_retired == True`, `fraction > patch_max_fraction`, `patch_max_fraction == 0`, or `patch_attempts >= patch_max_attempts`.
  - Ignores `minor`-only issues.
- `_build_patch_windows`:
  - Merges overlapping/adjacent windows cleanly; clamps to `[1, len(src_lines)]`.
- End-to-end mock-server chapter run:
  - `FAITH` fails on 2/40 lines -> `PATCH` splices only those 2 lines -> `VALIDATE -> BALANCE -> FAITH` passes without re-running `TRANSLATE`.
  - Malformed `PATCH` response (missing or extra line index) -> escalates cleanly to full `TRANSLATE` retry.
  - Exhausted `patch_attempts` -> escalates cleanly to full `TRANSLATE` retry.
- Run full suite (`python tests/run_all.py`) and verify zero prose `#` comments in `scripts/**.py`.