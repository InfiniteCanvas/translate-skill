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

(pending)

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
- **Run 3** (same environment, run inside the checkout at the branch point `822092b` with cwd = the checkout): (pending) — confirms the gate is green *in the checkout*, which is where every phase gate runs.

## D1 — P1 data layer

(pending)

## D2 — P2 job, init, migration, templates

(pending)

## D3 — P3 pipeline (whole-branch round)

(pending)
