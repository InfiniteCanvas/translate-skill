# PLAN: Targeted Line-Range Patching (Phase 1 / 1A)

- **Date:** 2026-12-04 (amended after the P1 static audit, same day)
- **Ledger:** `AUDIT-2026-12-04-targeted-patching.md`
- **Migration required:** **No.** The new `DEFAULTS` keys and the template edits resolve
  through the overlay chain, so they reach every project on its next run. The
  `.history.json` hash appends ship without a migration. That follows recent
  precedent (e143fa7, 7444d41, df8043b, 545ddd5, ec345f8) rather than the letter of
  AGENTS.md's `.history.json` clause; the maintainer ruled on it after P1.

---

## 0. Pinned functional goal (round-invariant; every audit tests against this)

> When FAITH rejects a chapter for defects confined to a few identifiable lines,
> the pipeline re-translates only those lines, with read-only context, in a PATCH
> stage. It then re-verifies the whole patched chapter through
> VALIDATE -> BALANCE -> FAITH. It falls back to the existing full-chapter retry
> whenever targeting is unsafe or fails. A chapter the targeted path does not apply
> to routes exactly as before. The extra model calls per chapter have a stated,
> tested upper bound.

**Success condition (decidable):**

1. **Patch success.** Given scripted model responses where FAITH rejects 2 of 40
   lines with valid anchors, the chapter reaches `translated` with no second
   TRANSLATE call. The stage-begin events after `patch_applied` are exactly
   `VALIDATE, BALANCE, FAITH`. The second FAITH prompt carries all 40 lines: the 2
   patched lines changed and the other 38 byte-identical.
2. **No-target chapters are unchanged.** Given scripted responses that yield no
   patch targets, for every ineligibility reason in §4.1, the chapter shows today's
   behaviour:
   - the same sequence of `stage`/`gate`/`attempt_failed` events;
   - the same `state["attempt"]`, `feedback` and `rejected` values;
   - the same number of model calls per job;
   - no `patch_*` event and no PATCH stage event.

   The FAITH prompt text and schema change globally and on purpose (§2.2, §3.1),
   so prompt bytes are outside this comparison.

   **Declared exceptions** (verified deviations, D1 audit):
   - A FAILURE with empty `reasons` but non-empty `issues` now saves feedback
     synthesized from the issues instead of the generic "rejected ... without giving
     reasons" line (§4.3.2).
   - A project whose resolved `faithfulness.md` does not ask for `"issues"` keeps
     the pre-change verdict schema and plain line arrays, and is never patched
     (audit A6).
   - The verdict bar is unchanged: severity grades the defects of a FAILURE and
     never constrains the verdict. A SUCCESS carries empty `reasons` and `issues`
     (audit A2 corrects §3.1).
3. **Escalation.** On every escalation path (malformed patch, unchanged patch,
   exception, budget exhausted, patched draft fails VALIDATE or FAITH):
   - exactly one `patch_escalated` event, with `reason` from the fixed set in §4.4;
   - `state["attempt"]` +1, `state["stage"] == "TRANSLATE"`;
   - `state["rejected"]` equals the last rejected draft;
   - the next TRANSLATE prompt carries the latest verdict's reasons.
4. **Bound.** Per full TRANSLATE attempt: at most `patch_max_attempts` PATCH calls
   and `1 + patch_max_attempts` FAITH reviews. Each FAITH rejection can also trigger
   one glossary investigation, and each BALANCE pass one cleanup judgment, so those
   scale with the FAITH count (audit A4). Per chapter: FAITH reviews
   `<= (max_attempts + 1) * (1 + patch_max_attempts)`, where `+1` is the existing
   glossary fix-retry grant. A test asserts the exact counts for an always-failing
   chapter.
5. **Crash safety.**
   - A crash during the PATCH call resumes at PATCH against the unpatched draft.
   - A crash after the splice save resumes at VALIDATE against the patched draft.
     `state["attempt"]` is unchanged.

### P1 decisions recorded

| # | Decision | Source |
|---|---|---|
| D1 | No migration. Append the template hashes to `.history.json`; the overlay chain carries the keys and templates. (First ruled "ship `v021`", then reversed by the maintainer during D1.) | maintainer, finding F9 |
| D2 | PATCH is a real stage in `STAGES` with its own arbitration template `consensus_patch.md` | maintainer, F2/F4/F11 |
| D3 | FAITH sees 1-based numbered lines and cites them; the output format carries `issues` | maintainer, F1 |
| D4 | The patch budget is per full TRANSLATE attempt (reset at each new attempt); the bound is stated as in §0.4 | maintainer, F3 option B |
| D5 | Tests use injected fakes, not the manual mock server; the pre-existing prose comments in `pipeline.py` are removed in this change | maintainer, F20/F21 |

---

## 1. Goals & Non-Goals

### Goals
1. FAITH receives source and translation as 1-based `{"i", "t"}` arrays. Its verdict
   carries line-anchored `issues` alongside self-contained `reasons`.
2. A new `PATCH` stage (between FAITH and GLOSSARY_EXPAND in `STAGES`) re-translates
   only eligible flagged lines and splices them into the draft. The chapter then
   re-enters at VALIDATE.
3. The patch budget, call bound, escalation and crash-resume behave as stated in §0.
4. Model behaviour is checkable offline:
   - no branching on provider or model identity;
   - PATCH goes through `_chat` for the `translator` job with `PATCH_SCHEMA`;
   - on the fixture, the patch prompt carries at most `|targets| * (2w+1)` line
     pairs and is shorter than the TRANSLATE prompt for the same chapter.

   Live runs on GLM-5.3-Flash, MiniMax-M3.1-Flash, DeepSeek-V4.1-Flash and Hy-MT3
   are validation outside the gate.

### Non-Goals
- No new provider job or required provider key. PATCH uses `providers.translator`
  and the translator's arbitrator block (`providers.consensus_translator` or the
  global `consensus`), with the `consensus_patch.md` arbitration prompt.
- No change to VALIDATE or BALANCE failure routing.
- No sweep of prose comments outside `scripts/lib/pipeline.py`. The other script
  files carrying them are listed in the ledger for a later change.

---

## 2. Config & Schema Changes

### 2.1 `scripts/lib/config.py` `DEFAULTS`
```python
"patch_max_fraction": 0.15,
"patch_max_lines": 8,
"patch_context_window": 3,
"patch_max_attempts": 2,
```
- `patch_max_fraction` (float 0.0–1.0): the maximum share of non-empty source lines
  that may be targeted. `0.0` disables patching. Short chapters rarely qualify (with
  5 non-empty lines, 1 target is 0.2), and that is intended: a full retry of a short
  chapter is cheap.
- `patch_max_lines` (int >= 0): the absolute cap on targets, so a long chapter cannot
  take 60 targets. `0` disables patching.
- `patch_context_window` (int >= 0): the read-only context lines on each side of
  each target.
- `patch_max_attempts` (int >= 0): PATCH calls allowed **per full TRANSLATE
  attempt**. `0` disables patching.
- Coerce and validate them the way the neighbouring numeric keys are (see
  `test_config_coerce.py`).

### 2.2 `VERDICT_SCHEMA` (`pipeline.py`)
```python
{
  "type": "object",
  "properties": {
    "verdict": {"type": "string", "enum": ["SUCCESS", "FAILURE"]},
    "reasons": {"type": "array", "items": {"type": "string"}},
    "issues": {"type": "array", "items": {
      "type": "object",
      "properties": {
        "line": {"type": "integer"},
        "severity": {"type": "string", "enum": ["critical", "major", "minor"]},
        "category": {"type": "string", "enum": ["omission", "distortion", "terminology",
                                                 "register", "untranslated", "alignment"]},
        "reason": {"type": "string"}},
      "required": ["line", "severity", "category", "reason"],
      "additionalProperties": False}}},
  "required": ["verdict", "reasons", "issues"],
  "additionalProperties": False,
}
```
- Keep `additionalProperties: False` at every object level, and no `minimum`
  (no lib schema uses it). Python enforces the bounds.
- Before changing it, grep every user of `VERDICT_SCHEMA`. A caller other than FAITH
  keeps its current schema, as a separate constant if needed.
- Code must tolerate a verdict with no `issues` key, for example from a project's
  own `faithfulness.md` override. Missing `issues` means no targets.

### 2.3 `PATCH_SCHEMA` (`pipeline.py`)
```python
{"type": "object",
 "properties": {"lines": {"type": "array", "items": {
     "type": "object",
     "properties": {"i": {"type": "integer"}, "t": {"type": "string"}},
     "required": ["i", "t"], "additionalProperties": False}}},
 "required": ["lines"], "additionalProperties": False}
```

---

## 3. Prompt Templates

Every edited or added template gets its new sha256 **appended** to
`assets/templates/.history.json`. Old hashes are never removed. A new template gets
a new key.

### 3.1 `faithfulness.md` (edited)
- `{{source_lines}}` and `{{translation_lines}}` are 1-based `[{"i": n, "t": ...}]`
  arrays **for the FAITH call only**, passed via `build_ctx(extra=...)`.
  GLOSSARY_EXPAND and TN_GENERATE keep their current context.
- Keep the existing verdict-calibration text (tasks 1–4) verbatim. Issues anchor a
  FAILURE; they do not redefine it.
- Output: `{"verdict", "reasons", "issues"}`.
  - On FAILURE, every reason is self-contained and starts with `Line N:` (N = the
    `i` shown), or `Line 0:` for a chapter-wide problem.
  - Every defect also gets one `issues` entry with the same `line`.
  - `line: 0` is reserved for systemic issues (register throughout, broken title,
    pervasive drift).
  - Never anchor an issue to a line whose source `t` is empty.
- Severity: `critical` = omission, inverted meaning, untranslated text,
  hallucination, broken alignment. `major` = wrong glossary term, wrong
  pronoun/speaker, a register break on a specific line. `minor` = preference, which
  never causes FAILURE on its own.
- On SUCCESS: `reasons` is `[]`; `issues` is `[]` or minor-only.

### 3.2 `consensus_reviewer.md` (edited)
- Reword rule 1 so a verdict that carries its own `issues` is one response shape.
- When merging `issues`:
  - Keep any well-grounded `line: 0` issue from **any** candidate. This is the
    conservative direction, because line 0 forces the full retry.
  - Dedupe by line plus substance.
  - Keep the merged `issues` and `reasons` consistent with the chosen verdict.

### 3.3 New `consensus_patch.md`
The arbitration prompt for PATCH candidates, selected through the new arbitration
override (§4.5).
- Structure check: the reply is `{"lines": [...]}` with exactly the requested `[FIX]`
  `i` set, no `title`, and never a `[CTX]` line.
- Then judge faithfulness of each `t` to its source line, then terminology, then
  style. The rest follows `consensus_translator.md`'s wording.

### 3.4 New `translation_patch.md`
- Follow `translation.md`'s frame and section order: glossary first, then
  `[Background Information]`.
- Placeholders: `{{source_lang}} {{target_lang}} {{glossary}} {{style}}
  {{background_section}} {{speech_section}} {{issues_block}} {{windows_block}}`.
  Only these, all of them produced by `build_ctx` or the PATCH stage. `fill()`
  raises on an unfilled one.
- Copy `translation.md` rules 3, 5, 6 and 7 (markup, delimiters, inline markdown,
  speech marks) verbatim.
- Re-translate **only** the `[FIX]` lines, from the source. Each `[FIX]` line's
  current text is labelled `REJECTED` and is there only so the model sees what was
  wrong. `[CTX]` lines are read-only and never emitted.
- If a listed issue plainly does not apply to its `[FIX]` line, return that line
  unchanged. The stage still escalates when **no** line changed (§4.4).
- `{{speech_section}}` = `findings.speech_structure` restricted to the `[FIX]` line
  numbers.
- `{{glossary}}` = `glossary.contextual` over the text of the windows.
- Add a row to the `file-formats.md` placeholder table.

---

## 4. Pipeline (`scripts/lib/pipeline.py`)

`STAGES = (TRANSLATE, VALIDATE, BALANCE, FAITH, PATCH, GLOSSARY_EXPAND, TN_GENERATE,
TN_DEDUP, ASSEMBLE)`. `STATE_VERSION` is unchanged: an old state file never holds
`PATCH`, and an old binary reading a new `PATCH` state resets it to TRANSLATE, which
is safe.

New state keys:
- `state.setdefault("patch_attempts", 0)`: patches spent in this full attempt.
- `state["patch"]`: the pending job, `{"targets": [...], "issues": [...],
  "feedback_mark": int}`, or absent.

Both appear in the `file-formats.md` state.json line.

### 4.1 `_select_patch_targets(verdict, src_lines, cfg, investigation, patch_attempts) -> list[int] | None`
Pure; returns sorted 1-based targets, or `None`.
1. Return `None` if any of `patch_max_fraction`, `patch_max_lines` or
   `patch_max_attempts` is `<= 0`, or if `patch_attempts >= patch_max_attempts`.
2. Return `None` if `investigation` has any `contaminated_terms`, whatever the
   action, the autofix flag or the retirement outcome. A confirmed over-bind is
   unsafe to patch against the same glossary.
3. Keep `issues` only if it is a list. Take as actionable every item whose
   severity is `critical` or `major`.
4. Return `None` if there is no actionable item, or if any actionable item:
   - has a `line` that is not an `int` (a `bool` counts as not an int);
   - has `line == 0`;
   - has `line` outside `1..len(src_lines)`;
   - points at an empty source line.
5. Reason anchoring. Every FAILURE reason must cite at least one line number via
   `Line(s) N`. Every cited number must be `>= 1` and appear among the `line`s of
   `issues` (any severity). Otherwise return `None`: the reason is systemic.
6. Let `targets` be the unique actionable lines. Return `None` if `targets` is
   empty, if `len(targets) > patch_max_lines`, or if
   `len(targets) / non_empty_count > patch_max_fraction`.
7. Return `None` if the estimated output cost of the targets exceeds the
   translator's pack cap. Use the per-line estimator TRANSLATE packing uses
   (`_line_output_cost`).
8. Return `sorted(targets)`.

### 4.2 `_build_patch_windows(src_lines, cur_lines, targets, window) -> list[tuple[int, int]]`
- Spans are `[max(1, t-w), min(n, t+w)]`, merged when `next_start <= prev_end + 1`.
- A separate renderer produces the `windows_block`:
  - every line as `i`, source text and current translation;
  - target lines marked `[FIX]`, with their current text labelled `REJECTED`;
  - all other lines marked `[CTX]`.
- `issues_block` lists, per target, `Line N (severity/category): reason`.

### 4.3 FAITH rejection: the order of operations (and only this order)
1. Verdict recorded, feedback extended, gate logged (as today).
2. `fb`: if `reasons` is empty but `issues` is not, build it as
   `Line N (severity/category): reason`, so the retry never loses its diagnosis.
3. Term declines:
   - `_record_term_declines` runs on every rejection.
   - In a patch round (`patch_attempts > 0`) it **replaces** the current attempt's
     last `term_declines` entry instead of appending one. The whipsaw history stays
     one entry per full attempt.
4. `_investigate_glossary_rejection`, then `_handle_overbind`, then the
   contested-term stop. All three are unchanged.
5. **Only then** the patch decision. The selector is called only when
   `faith_rejected` is True; a FAITH failure by exception never patches.
   - If targets are found: set `state["patch"]` (with `feedback_mark` = the length
     of `state["feedback"]` before step 1 extended it), set
     `state["stage"] = "PATCH"`, `save_state`, then `continue` the loop. Neither
     `attempts_run` nor `state["attempt"]` is incremented.
   - Otherwise: the existing failure tail, unchanged.

### 4.4 The PATCH stage block
It runs only when `start_idx == _STAGE_IDX["PATCH"]` and `state.get("patch")` holds
a job.
- `stage_enter("PATCH")` prints
  `[init] PATCH (attempt N): patch k/K, lines a, b, c`, followed by `stage_exit`.
- The call: `_chat(..., "translator", prompt, json_schema=PATCH_SCHEMA,
  max_tokens=<sized from the targets, capped at the pack cap>, chapter=file,
  arbitration="patch")`.
- The whole call and its validation sit inside `try`:
  - `PipelineError` (which includes `LLMFatal`/`LLMExhausted`) is re-raised.
  - Any other exception becomes an escalation with reason `error`.
- Validation (escalation reason in brackets):
  - parse failure or the wrong shape [`malformed`];
  - `{i} != set(targets)`, including duplicates [`index_mismatch`];
  - an empty `t` for a non-empty source line [`empty_line`];
  - no target whose text differs from the current line [`unchanged`].
- **Success**, in ONE `save_state`:
  - splice the lines;
  - `patch_attempts += 1`;
  - truncate `state["feedback"]` to `feedback_mark`, dropping the reasons the patch
    addressed;
  - pop `state["patch"]`;
  - set `state["stage"] = "VALIDATE"`.

  Then rewrite `draft/<stem>.md` and `draft/<stem>.lines.json` and log
  `patch_applied` (`chapter, attempt, patch, target_lines, fraction`). Print
  `[ok] patch k/K applied to N line(s) - re-verifying`, then `continue` without
  incrementing `attempts_run`.
- **Escalation:**
  - log `patch_escalated` (`chapter, attempt, reason`), with reason one of
    `malformed | index_mismatch | empty_line | unchanged | error`;
  - print `[warn] patch escalated (<reason>) - full retranslation`;
  - pop `state["patch"]`;
  - set `failed_stage = "FAITH"` and fall into the existing failure tail.
- A patched draft that later fails VALIDATE or FAITH, with no further targets or no
  budget left: the selector returns None (budget) or VALIDATE fails. It takes the
  existing tail and logs `patch_escalated` with reason `exhausted` or `validate`,
  **only** when this full attempt applied at least one patch. A chapter that never
  patched emits no `patch_*` event.
- The shared failure tail resets `state["patch_attempts"] = 0` and pops
  `state["patch"]`. This is the only reset point, so it holds on the VALIDATE path
  too.

### 4.5 `consensus.chat` arbitration override
- Add an optional `arbitration: str | None = None`. When set, `_resolve_template`
  resolves `consensus_<arbitration>.md` (project overlay first, then shipped)
  instead of `consensus_<job>.md`.
- The arbitrator block is still `config.consensus_provider(cfg, job)`.
- Trace and ledger fields add `"arbitration": "patch"`. Fan-out stays as configured
  (AGENTS.md provider routing).

### 4.6 Re-verification, rounds and observability
- `stage` and `gate` events carry `"round"`: 0 for a full attempt's first pass,
  k after the k-th patch.
- `logdashboard._stage_spans` keys on `(stage, attempt, round)` and `logreport`
  likewise, so a second VALIDATE pass in the same attempt no longer overwrites the
  first.
- `chapter_end.attempts` keeps counting full attempts.

### 4.7 Logging and dashboard
- `patch_applied` / `patch_escalated` are tier-1 orchestration events (not the call
  ledger). List them in the event catalogues.
- `logdashboard.collect` adds per chapter
  `"patches": {"applied": n, "escalated": n}` and run totals.
- `render` shows `Targeted patches: A applied, E escalated (hit-rate X%)` when
  either count is > 0.
- Register the `{lines}` patch response shape in `_SHAPE_REGISTRY`.
- Document the `report.json` keys.

### 4.8 Remove prose comments from `pipeline.py`
- Remove every prose `#` comment in `scripts/lib/pipeline.py`. Where one carries
  rationale that no docstring already states, move that rationale into the doc
  mirror (`file-formats.md` or `maintenance.md`).
- Do not touch other script files.

---

## 5. Migration
None (see D1). `scripts/migrations/` and `tests/test_migrate.py` stay unchanged.

## 6. Docs (same change, per AGENTS.md)
- `references/file-formats.md`:
  - DEFAULTS mirror;
  - `VERDICT_SCHEMA` / `PATCH_SCHEMA`;
  - placeholder table rows for the two new templates;
  - the state.json line (`patch_attempts`, `patch`, PATCH stage);
  - tier-1 event catalogue;
  - `report.json` keys.
- `SKILL.md` and `README.md`:
  - stage flow including PATCH;
  - retry behaviour;
  - the new console lines (`[init] PATCH`, `[ok] patch ... applied`,
    `[warn] patch escalated`);
  - the per-chapter call counts and the §0.4 bound;
  - the README event catalogue and thresholds key list.
- `references/maintenance.md`: the retry narrative (patch before full retry) and the
  rationale moved out of the `pipeline.py` comments.
- `config.local.EXAMPLES.md`: cost model with the patch bound.
- `references/cli.md` / `gen_cli_doc`: only if CLI output changes.

## 7. Tests
Gate: `PYTHONIOENCODING=utf-8 uv run tests/run_all.py`, run three times. On this
host's cp1252 console, two suites crash on CJK output without the variable; that is
pre-existing.

- `tests/test_patch_targets.py`: unit tests with no docstrings or comments.
  - `_select_patch_targets`:
    - eligible single and multi-line cases;
    - `None` for each of: line 0, non-int and bool lines, out of range, empty
      source line, all-minor, missing `issues`, an unanchored reason, a reason citing
      a line not in issues, fraction too high, too many lines, each disable switch at
      0, budget spent, contaminated terms (autofix off, action `keep`, already
      fixed), and over the pack cap.
  - `_build_patch_windows`: merge, adjacency, clamping.
  - The renderer's `[FIX]`/`[CTX]`/`REJECTED` markers.
- `tests/test_patch_flow.py`: integration, with a module docstring only (no per-case
  docstrings, even where neighbours have them).
  - Fake `pipeline._chat`. Its sniffer matches the PATCH marker before the translate
    fallback, and its scripted verdicts carry `issues`.
  - Cases:
    - §0.1, with full event/prompt assertions;
    - §0.2, once per ineligibility reason, compared with the same run with
      patching disabled;
    - §0.3, for each escalation reason;
    - §0.4, with `max_attempts=3`, `patch_max_attempts=2` and an always-failing
      FAITH: exact PATCH and FAITH call counts, outcome `needs-review`;
    - §0.5, both crash points;
    - a two-block translator, where the arbitration prompt is `consensus_patch.md`
      and makes no `title` demand;
    - a whipsaw case where patches flip a term's decline status and the chapter
      still reaches the full retry;
    - a patched mid-speech line gains no quote mark;
    - the FAITH prompt contains `"i": 37` for line 37.
- Update `test_pipeline_log_events.py`: a clean run's `stages_run` is `STAGES`
  without `PATCH`. That reflects the new truth and keeps the assertion's strength.
- Also update `test_log_dashboard.py` (patch counts, round-keyed spans) and
  `test_config_coerce.py` (the new keys).
- Comment check: zero prose `#` comment tokens on the `+` lines of the branch diff
  under `novel-translator/scripts/` and `tests/`, plus none left in `pipeline.py`.
  The allowed constructs are the shebang, the PEP 723 block and `# type: ignore[...]`.
