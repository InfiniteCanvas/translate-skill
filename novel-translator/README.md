# novel-translator

A staged, resumable novel-translation tool. It drives a self-hosted
OpenAI-compatible endpoint (sglang) through multiple passes per chapter --
line-indexed translation, glossary-consistency checks, a model faithfulness
gate, translator's notes -- while a project-local glossary keeps names and
terms consistent across the whole book and a rolling story-so-far recap
(one cheap extra call per chapter) keeps every prompt aware of the plot so
far. Finished chapters assemble into a validated epub3.

## Prerequisites

- [uv](https://docs.astral.sh/uv/) -- runs the CLI with its inline dependencies
- Docker with an `epubcheck` image available (EPUB validation; used by
  `build-epub`, including the automatic background rebuilds, or pass
  `--skip-check`)
- A running sglang endpoint serving an OpenAI-compatible `/v1` API (or any
  OpenAI-compatible / Anthropic-compatible hosted endpoint -- each provider
  block declares its wire `protocol`)

All commands look like this:

    uv run <path-to>/novel-translator/scripts/translate.py <command> --project <dir>

`--project` defaults to the current directory and may also be given before
the subcommand.

`references/cli.md` is the full command surface — every subcommand (including
the nested `glossary` actions), every flag with its default and requiredness,
and the exit codes. It is generated from the script's argparse tree by
`scripts/gen_cli_doc.py`, and `tests/test_cli_doc.py` fails the gate when the
committed file no longer matches that tree, so a command added without
regenerating it is caught rather than published. The sections below cover what
each command *does*.

On Linux you can put it on your PATH instead (the script's shebang runs it
through uv automatically):

    ln -s <path-to>/novel-translator/scripts/translate.py ~/.local/bin/novel-translate
    novel-translate status --project <dir>

## One-time setup

1. Make a project directory and put source chapters in `source/` named
   `CHAPTER_NNNN.md` (exactly 4 zero-padded digits, no suffix — that is the
   only accepted spelling). Any other shape is
   skipped, and `init`/`sync` print a `[warn]` naming each skipped file and
   why — so check that output before trusting the chapter count. Frontmatter is
   optional; `init` backfills novel-level fields and chapter titles.
   Starting from a website instead of files? `references/ingestion.md`
   walks through scraping a novel: TOC discovery, converting pages to
   chapter files, and the naming pitfalls. After init, newly downloaded
   chapters are picked up with `uv run scripts/translate.py sync`, which
   rebuilds `chapters.json` and preserves existing statuses. Both `init`
   and `sync` also repair the source (a site's chapter heading fused
   into the first paragraph, a duplicated opening block -- never a chapter
   that already has a translation, which is reported instead) and write
   what the book is missing to `logs/completeness.json`: how many
   chapters the source says the book has against how many the project
   holds, the positions the source has not published, and the chapters
   that look cut short.

2. Initialize the project:

       uv run scripts/translate.py init --project . \
           --title "<original title>" --author "<author>" \
           --source-url "<url>" --source-lang zh --target-lang en

   This writes `config.json`, `novel_info.json`, an empty `glossary.json`,
   `characters.json` and `tn_history.json` (on a fresh init or under `--force`),
   creates an empty `templates/` that overlays the
   skill's own prompt templates (nothing is copied in — drop a file there to
   override one), copies a style guide to `style.md`, seeds the glossary from
   any matching asset catalogues, and prepares a cover (scraped from the
   source URL or generated; `--cover-url URL` points at a cover image
   directly). `init` refuses to overwrite an existing `config.json`;
   `--force` reinitializes, resetting `glossary.json`, `characters.json`
   and `tn_history.json` to empty and deleting `story_state.json` (the
   per-chapter `notes/` sidecars survive with their translated chapters).
   Only `--force` resets those four files: re-running `init` without it
   on a directory whose `config.json` was deleted preserves them and
   prints `[init] preserving existing glossary.json, characters.json,
   tn_history.json, and story_state.json (pass --force to reset)`.
   Init also turns the project directory
   into a git repository (with a project-local git identity -- nothing
   global is touched), and every following action is committed with a
   descriptive subject, so `git log` is a labeled backup of the project.

   If you keep a `config.local.json` in the skill directory (optional, and
   gitignored so it never gets committed), every command resolves through it
   automatically -- your endpoint, model, and auth are written once and reused
   by every project you start, instead of being retyped per novel. It is
   never copied into a project, so editing it changes every project's
   behaviour at once. To see what a project resolves to:

       uv run scripts/translate.py sync-config --project .

   `sync-config` is report-only and writes nothing: it prints each provider
   job's resolved endpoint and model, plus the layer order, so you can see
   which layer is answering for which key. An absent overlay file is a clean
   no-op, not an error; a malformed one exits 2 with a `[FAIL]` line rather
   than leaving the project pointed at the wrong endpoint. Merge rules: an
   overlay `providers.<job>` given as an array replaces that job's blocks
   wholesale, while a single block object merges into the blocks below it
   (so `{"model": "x"}` keeps the `base_url` and auth it merges onto). The
   overlay may not carry `version`.

   The shipped defaults carry no endpoint, so every provider block must
   resolve a non-empty `base_url` from the overlay or the project; a config
   that resolves none is refused at load with the job named (exit 2) rather
   than failing at the first API call. An inline `"api_key"` stays in the
   gitignored overlay and never reaches a project file -- both commands
   still print a `[warn]` naming each one, and `"api_key_env": "MY_KEY"`
   keeps it out of every file.

   After updating the skill itself, upgrade existing projects in place:

       uv run scripts/translate.py migrate --project .

   `migrate` is non-destructive and re-runnable: it brings a project up
   to the current skill version (new config keys, templates shipped
   since the project's init, and `v010`'s rename of source chapters to the
   fixed 4-digit `CHAPTER_NNNN.md` form, which carries `chapters.json`,
   `story_state.json` and the per-chapter artifacts with it) and never touches
   `glossary.json`,
   `tn_history.json`, or `story_state.json` -- that reset is
   `init --force`'s job. Step v021 creates an empty `characters.json` when the
   project has none (an existing one is left untouched) and drops a
   `providers.characters` block that only mirrors `providers.glossary`, so the
   characters job follows glossary again. Extra chapters (a retired letter suffix,
   `Chapter_0042a.md`) are deliberately left alone: `migrate` prints a `[warn]`
   naming each one and asks you to give it its own chapter number, checking
   against the table of contents — the mechanical rename would collide with a
   real chapter. Templates
   missing from the project are copied without asking; a copy that
   differs from the shipped one prompts, per template,
   `templates ~ <name>.md differs from the shipped copy - overwrite
   it? [y/N]` (Enter/n keeps the project's version, y overwrites;
   `--force` answers y to all, and non-interactive runs (piped,
   scripted, CI) keep differing templates with a `[warn]`; `--dry-run`
   reports without writing). An up-to-date project
   still gets this template maintenance pass (read-only when clean,
   version stamp untouched; a missing repository is backfilled), so
   `migrate --force` refreshes stale
   templates on current projects too. Each applied step is committed
   once it lands (`migrate: vNNN <description>`). The newest step, v014,
   **also rewrites nothing** (DESCRIPTION: `a provider failure that exhausts
   its retries is now fatal (exit 3) instead of degrading quietly, and Z.AI
   irrecoverable codes skip the retry ladder; report provider blocks with no
   usable credential`). It adds no key and reads the raw config, reporting the
   one thing that would now stop a run at its first call rather than degrade:
   a provider block with no usable credential. `[FAIL]` when the block names
   no `api_key`/`api_key_env` at all, `[warn]` when an `api_key_env` is merely
   unset in the shell running `migrate` — common, and usually correct for the
   shell the operator will actually use. Before it, v013
   **also rewrites nothing** (DESCRIPTION: `provider max_tokens_limit: a block
   may declare its provider's hard output ceiling, which binds the consensus
   synthesis too; report a consensus block the merge would exceed`). It adds no
   key — `max_tokens_limit` is optional and absent means "no declared limit",
   so there is nothing to materialize — and reports the case it can see from the
   file: the consensus merge would be sent more than that block's own
   `max_tokens`, and the block declares no `max_tokens_limit`. That is the shape
   that answers `HTTP 400` when the declared number is the provider's wall, and
   the failure is quiet: the merge degrades to one candidate. The line names the
   number that would go on the wire and says the configuration is fine as long
   as your provider accepts it. Before it, v012
   **also rewrites nothing** (DESCRIPTION: `decouple translate_max_output_tokens
   from provider max_tokens (the key is now a ceiling a block can lower, not an
   override; report mismatched translator pairs)`). It reads the raw config
   and reports: where `translate_max_output_tokens` exceeds the tightest
   `providers.translator` block, the block now wins as a hard ceiling and
   chapters pack to the block instead — so a chapter already mid-translation
   re-packs and restarts, and the line says so and tells you which number to
   change. It rewrites nothing because a resolution-rule change has no
   old-default sentinel to match on the way v009 had: neither number is wrong,
   they just no longer mean the same thing. Before it, v009
   raises the translation output budget (DESCRIPTION: `raise the
   translation output budget to 64k (translate_max_output_tokens
   8192->65536 and provider max_tokens 16384->65536, together)`):
   `translate_max_output_tokens` goes 8192 -> 65536 and every provider
   block still at 16384 goes to 65536 in the same step, because the
   truncation-retry cap is clamped to the smallest translator
   `max_tokens` -- raising only one would make the retry smaller than the
   attempt it retries. Values are rewritten only where they still equal the
   old default, so your own numbers are preserved. Reasoning-capable hosted
   models draw from this same budget (GLM-5.3 measured ~10.5k reasoning
   tokens on a translator's-notes pass), which is why the ceiling went up.
   Before it, v008 landed the provider-array batch (DESCRIPTION: `provider
   arrays + the consensus job (multi-model consensus); ship consensus.md`):
   every
   `providers.<job>` value is normalized to an array of provider blocks
   (a legacy single-block dict wraps into a one-element array; every
   user-set key kept verbatim) and the new `consensus` job is
   materialized (exactly one block), while the template sync ships the
   new `consensus.md` (the multi-model synthesis prompt); v007 landed
   the rolling-recap batch (DESCRIPTION: `materialize the recap
   provider job; ship recap.md and notes_review.md; refresh
   tn_generate.md`): the new `recap` provider block is folded into
   config.json (no new top-level key -- an omitted job inherits the
   `translator` block), the template sync ships the new `recap.md`
   (rolling story recap) and `notes_review.md` (`review notes` tier)
   prompts, and `tn_generate.md` is refreshed to the rewritten
   glossary-aware categorized version; v006
   backs the guide-only unit category (templates only -- no config
   change): `tn_generate.md` asks
   for a conversion note at a transliterated unit's first chapter
   occurrence, and `glossary_review.md` exempts `category: "unit"` entries
   from the mundane judgment; v005
   rewords the shipped glossary templates so glossary terms are restricted
   to named entities, named actions, and titles bound to a name
   (DESCRIPTION: `restrict glossary terms to named entities, named
   actions, and name-bound titles`; templates only -- no config change);
   v004 materializes the
   `min_term_occurrences` default (the novel-wide significance gate for
   glossary expansion); v003 gives existing
   projects the git repository -- it materializes the `git_commits`
   default and runs `git init` on the project, so even a repo's first
   commit captures the fully migrated state.

   Style is preset-based -- zero LLM calls at init. Pick with
   `--style <name|path>`: `classic` (default; standard xianxia/wuxia
   register), `transmigration` (modern protagonist voice + internet
   memes against a classic cultivation world), `modern` (contemporary
   settings), `literary` (elevated epic register), or a path to your own
   .md file. `style.md` is hand-editable (picked up on the next
   translate); drop .md files into the project's `styles/` to add or
   override presets. `styles` lists the presets (name + description):

       uv run scripts/translate.py styles --project .

   `--background "<2-4 sentences>"` records novel context for the
   translator's background frame. `--style auto` keeps the legacy
   model-generated profile (one LLM call over sampled chapters; the
   `profile` command regenerates it later).

3. Verify the endpoint answers for every job:

       uv run scripts/translate.py ping --project .

   `ping` tries `GET /models` first (with auth headers when the provider
   has `api_key`/`api_key_env`); hosted providers with an explicit `model`
   configured that don't serve that route fall back to a minimal chat
   completion, so an `[ok] ... (chat ok; /models failed: ...)` line still
   means the provider works. One line per provider block: single-block
   jobs keep the bare padded job name (`[ok] translator <url> ->
   <model>`), while the blocks of a multi-block job are index-suffixed
   (`[ok] translator[0] <url> -> <model> (config model: <m>)`,
   `[ok] translator[1] ...`) and a repeated model inside one job warns
   (`[warn] translator[i]: same model as translator[j] (<model>) -
   candidates will be near-identical`).

## Daily loop

    uv run scripts/translate.py status --project .
    uv run scripts/translate.py translate --next 3 --project .

`--next N` takes the next N pending or in-progress chapters; `--chapters A-B` (or a spec
like `1,3-5,CHAPTER_0007.md`) picks chapters explicitly. Chapters run
strictly in sequence on purpose: the glossary, note history, and rolling
story recap build up as you go. Ctrl-C is safe at any point -- per-chapter
state is saved and a
rerun resumes where it stopped (mid-TRANSLATE down to the part: long
chapters split by per-line token-budget packing, and each validated part is
persisted, so a rerun continues at `[init] resuming translation at part
k/n`). Chapters in `needs-review` are skipped by
`--next`; they wait for `retry` or `mark`. Already-`translated` chapters
are skipped too; pass `--force` to retranslate them. Every finished
chapter lands as its own commit -- `translate: chapter NNNN (translated)`
or `translate: chapter NNNN (needs-review)` -- so the project's git
history grows one labeled entry per chapter. Each translated chapter also
refreshes a ≤ 120-word "story so far" recap in `story_state.json` (one
`recap`-provider call after assembly — a multi-model array fans it out
and merges via the consensus provider; the next chapter's prompts receive
it as context — advisory only, a recap failure never fails a chapter, and
retranslating a chapter refreshes only its own entry). Each accepted
chapter also runs one advisory `characters`-provider call that updates a
project-owned `characters.json` (canonical names, aliases, pronouns, voice,
address forms); the matching characters ride the TRANSLATE/FAITH/PATCH prompts
as a `[Character Voices]` block, and a failure there never fails a chapter
(`characters_enabled: false` turns it off). A recap that was
skipped or failed can be regenerated deliberately:

    uv run scripts/translate.py recap --chapters 7-9 --project .

The command rebuilds the selected entries from `translated/`, anchors each on
the nearest earlier stored recap, and exits 1 if any chapter failed.

Each chapter goes TRANSLATE → VALIDATE → BALANCE → FAITH → PATCH →
GLOSSARY_EXPAND → CHARACTER_UPDATE → TN_GENERATE → TN_DEDUP → ASSEMBLE. When the faithfulness
reviewer rejects a chapter, it names the lines at fault (`Line N: ...`, with
a severity per line). If the critical and major ones are a handful of real
lines -- at most `patch_max_lines` and `patch_max_fraction` of the chapter,
no chapter-wide `Line 0` problem, no line-alignment defect, no glossary
over-binding found or left unruled-out -- only those lines are
re-translated, with a few read-only non-empty lines of context on each side
and the glossary, background and speech guidance for them. Every applied
patch is re-verified: the whole patched chapter goes back through VALIDATE,
BALANCE and FAITH:

    [CHAPTER_0042] [init] PATCH (attempt 1): patch 1/2, lines 12, 37
    [CHAPTER_0042] [ok] patch 1/2 applied to 2 line(s) - re-verifying

Any other rejection -- and a patch that fails, a patched chapter that fails
VALIDATE or whose review errors, or one that is rejected again and cannot be
patched further -- falls back to the full retranslation the chapter always
had, announced as `[warn] patch escalated (<reason>) - full
retranslation`. The rejection's reasons stay in the feedback until the
patched chapter's review returns a verdict, so a patch that never got judged
leaves them for the full retry. A project `faithfulness.md` customized before
line anchors (no `"issues": [` output example in it) keeps working with plain reasons and is
simply never patched.

A patch costs a `translator` call over just those lines plus one more
review; per full attempt there are at most `patch_max_attempts` patches and
`1 + patch_max_attempts` reviews, and per chapter at most `(max_attempts +
1) × (1 + patch_max_attempts)` reviews (12 with the defaults, the `+ 1`
being the one glossary fix-retry a chapter can earn) and `(max_attempts + 1)
× patch_max_attempts` patches (8). Every rejection may also run the glossary
investigation (`verify` calls; skipped with `--no-verify`, and only when its
free pre-filter fires), and every BALANCE pass before a review may run one
glossary cleanup call when drift signals exist and `glossary_auto_cleanup`
is on, so both scale with the review count. With a multi-model array each of
these is several candidate calls plus one merge. The numbered lines also
make each review prompt somewhat larger (roughly 9 tokens even for a blank
line).

## Human review

- Read `translated/CHAPTER_NNNN.md` (one paragraph per line).
- Either hand-edit the file directly -- the epub builds from the file
  as-is -- or fix the cause (a wrong `glossary.json` term, a prompt
  template) and retranslate:

      uv run scripts/translate.py retry --chapters 7 --project .

  or retry every failed chapter at once:

      uv run scripts/translate.py retry --failed --project .

- To see why a chapter is stuck:

      uv run scripts/translate.py status --why --project .

  prints the last few accumulated feedback entries (from any stage —
  translate, validate, or faith) for every `needs-review` chapter.
- Fully manual chapters: write `translated/CHAPTER_NNNN.md` yourself
  following the format described in `references/file-formats.md`, then:

      uv run scripts/translate.py mark --chapters 7 --status translated --project .

- Balance drift signals (advisory, never blocking) trigger automatic pruning
  of mundane glossary terms (console: `[glossary] retired mundane term
  '...' (<reason>)`, applied only once the chapter's translation is accepted); kept
  signals are surfaced to the faithfulness reviewer, which
  makes the final pass/fail call on terminology. The `glossary_cleanup`
  trace events in the chapter's orchestration timeline
  (`logs/run-<run_id>.jsonl`) show each removal (source + reason)
  and the kept terms; disable the pruning with `glossary_auto_cleanup:
  false`.

## Glossary and notes upkeep between batches

`glossary.json` and `tn_history.json` are plain JSON -- edit them freely;
the next `translate` run picks the changes up. To re-run catalogue
seeding:

    uv run scripts/translate.py seed --project .

`--min-count N` overrides the seed threshold for the run;
`--catalogue PATH` (repeatable) seeds from explicit catalogue files,
bypassing the language filter. The commands in this section commit their
own action to the project's git history -- `seed: N glossary term(s)`,
`review: glossary audit` (suffixed `review: glossary audit (N fix(es)
applied)` when `--fix` landed fixes), `review: notes audit`, `glossary
replace` / `util replace`, and
`tn: re-check notes` (when at least one chapter changed -- or only
`tn_history.json` drifted, since kept notes bump `times`/`last_order`
even when every sidecar is identical).

To find entries before editing them (read-only; see Bulk review fixes for
the matching semantics):

    uv run scripts/translate.py glossary search --project . TERM \
        [--max-distance N]

To sanity-check a term before hand-adding it -- or to see why expansion
skipped a proposal -- count its occurrences across the source chapters
(read-only):

    uv run scripts/translate.py glossary count --project . TERM \
        [--variants "A,B"] [--chapters SPEC] [--min N]

    [glossary] count '裴小丫' (+1 variant(s)) across 42 chapter(s)
    [glossary] CHAPTER_0003.md: 2
    [glossary] total: 7 occurrence(s) in 2/42 chapter(s)
    [ok] '裴小丫' meets the significance threshold (min 3)

Automatic glossary expansion is gated the same way: a proposed brand-new
term is only added when it occurs at least `min_term_occurrences`
(default 3) times across the whole novel -- and the gate covers new
variants too: a re-proposal of an existing entry is not re-gated on its
source, but each NEW variant it carries must clear the same floor, and a
below-threshold variant is dropped. Never gated: real merges, and
already-present variants being restated. Below the threshold the command
prints
`[warn] '<term>' is below the significance threshold: <total> < <min>`
and exits 1.

To audit entry quality (nothing else does -- the balance check only
counts occurrences, cleanup only judges drift-flagged terms):

    uv run scripts/translate.py review glossary --project .

Two tiers: deterministic heuristics (duplicate/variant collisions, a
translation shared by several entries, translation still in the source
language or equal to the source, a missing category (info -- legal for
minimal hand-added entries, other stages treat it as "other"), unknown
category, non-CJK text in a CJK entry's variants) plus the glossary
model judging alignment,
definitions, categories, cross-entry conflicts, and mundane entries --
class nouns like 麦穗 "wheat stalks", standalone titles, and kinship or
address terms ("great grandmother") that never belonged in the glossary
(seeded/catalogue and `category: "unit"` entries exempt) -- in batches of 40 by default
(`review_batch_size`; `--batch-size N` overrides for the run).
Report-only by default -- one
`[glossary] warn|info '<source>' -> '<translation>': <kind> - <reason>`
line per finding plus a summary (console: `[glossary] review: N entries
(B model batch(es) of up to S)` before the model calls, `[glossary]
reviewing batch i/n` per batch, `[glossary] warn batch i/n review
failed - <error>` after a failed batch, then the post-run `[glossary]
review: N entries, W warn / I info findings` with outstanding counts);
`--fix` opts in to guarded fixes
(model-suggested fixes only: direct model-tier warn findings, or a
suggestion the merge borrowed onto a heuristic finding;
translation/definition/category only; validated; conflicting and
already-applied suggestions skipped (re-runs are safe); prints
`[glossary] fixed ...` per change). Mundane findings carry
no suggestion -- `--fix` never retires them; their `- Command:` bullet
does. Exit 0 clean or info-only, 1 warns remain, 2 usage error (review
flags are per subject: `review glossary` accepts `--fix` and
`--batch-size`, `review notes` accepts `--chapters` and `--batch-size`,
`review fix` accepts `--glossary` / `--dry-run` / `--stale-ok` /
`--exit-on-error`;
anything else exits 2 with
`[FAIL] --<flag> does not apply to 'review <subject>'`; `--fix` on
`review fix`/`review notes` keeps its own message,
`[FAIL] --fix applies to 'review glossary' only; not 'review <subject>'`). Cost
ceil(N/review_batch_size) model calls (each batch fans out to every
model when the job's provider array is multi-block).

Every run also writes `<project>/review-report.md` (filename from the
`review_report_path` config key; overwritten each run,
clean runs included; console: `[glossary] report: <path>`): a YAML
frontmatter block with the run's counts (entries reviewed, batch errors,
glossary digest, outstanding warn/info, machine-applicable vs manual-review tallies, and
the `[N]` indices of the manual-review findings), then the numbered
outstanding findings in two sections -- `## Machine-applicable` (apply
with `review fix`) first, then `## Needs manual review` (decide yourself
or hand to an agent); warn before info, source-ascending within a
severity -- each finding with its reason, suggestion, tier, the full
glossary entry as JSON, an Action line (model-written when available,
else a per-kind template), and, in the machine-applicable section only, a
`- Command:` bullet on every finding whose fix is fully determined by its
structured fields -- a mundane entry's bullet is `glossary retire --source
S`, which deletes the entry and appends its source to glossary.json's
top-level `retired` list so seeding and glossary expansion never re-add
it. Findings fixed by `--fix` drop out of the numbering into
a "Fixed automatically" section; guarded-out suggestions sit under "Fixes
skipped (need a decision)", and a footer walks the next steps (hand-edit
glossary.json, `review fix --glossary review-report.md` for the offline
batch path, re-run to confirm exit 0, `retry --chapters N` for chapters
already translated with a wrong rendering). The report is meant for
delegating fixes by index:

    fix items 1, 4, and 5 in review-report.md doing what was suggested

For the offline machine-actionable path, run
`uv run scripts/translate.py review fix --glossary review-report.md
[--dry-run] [--stale-ok] [--exit-on-error] [--no-verify] [--strict]`: it runs every
`- Command:` bullet in the
`Machine-applicable` section as a subprocess (`glossary replace | set |
merge | retire`), in order, and exits 0 on full success or full no-op, 1
if any command failed (continues past failures by default;
`--exit-on-error` to stop at the first), 2 on a missing/unreadable report
or a report with no machine-applicable commands. `review fix` accepts
exactly `--glossary` (the report path, not a glossary selector --
`review glossary --glossary X` is a usage error), `--dry-run`,
`--stale-ok`, and
`--exit-on-error`; any other review flag exits 2 with
`[FAIL] --<flag> does not apply to 'review <subject>'` (`--fix` keeps
its own message: `[FAIL] --fix applies to 'review glossary' only; not
'review <subject>'`). A stale report -- one whose `glossary_digest`
frontmatter no longer matches the live glossary.json -- is refused with
exit 1: `[review fix] report is stale (glossary changed since
generation) - regenerate with review glossary`; `--stale-ok` skips the
check. Legacy reports (the
pre-split format: no frontmatter, severity-grouped findings, no
`- Command:` bullets, old `- Command:` header that records the generating
command) are synthesized on the fly from the structured parts alone -- no
`review glossary` re-run needed.

When a glossary translation changes (hand edit or `review glossary --fix`),
chapters already translated still carry the old rendering. Rewrite it in
place -- no retranslation needed:

    uv run scripts/translate.py glossary replace --project . --source 灵根 \
        --translation "spiritual root" [--keep-alt] [--no-build] [--dry-run]
    uv run scripts/translate.py util replace --project . \
        --source "spirit root" --target "spiritual root" [--dry-run]

`glossary replace` finds the entry by source or variants (exit 2 unknown),
rewrites the old rendering across chapters first, and saves the translation
to glossary.json last (a no-op, exit 0, when it already equals the new
one). That ordering makes a mid-rewrite failure recoverable: glossary.json
still says the old translation, the console prints `[warn] replace
incomplete: k/N chapters rewritten; glossary.json not updated - re-run the
same command to finish`, and the command fails cleanly (exit 2); re-running
the same command completes it (already-rewritten chapters match zero
occurrences and are skipped, so the re-run is idempotent). `util replace`
is the raw phrase -> replacement variant for arbitrary term fixes. Both are
offline (no LLM calls) and match smartly: case-insensitive, words joined
by spaces or hyphens, optional es/s/ed/ing inflection on the last word
(capitalization preserved, inflection re-appended -- Spirit Root ->
Spiritual Root), CJK as literal substrings, `[^N]` markers untouched. Only
the chapter body is rewritten (frontmatter byte-verbatim, only files with
matches, atomic LF; chapters come from the manifest). By default the old
rendering is pruned from the entry's `alt_translations` (a stale alt would
mask balance drift); `--keep-alt` keeps it. `--dry-run` prints the glossary
diff and per-chapter counts. Exit 0 success, 2 usage error (no manifest,
unknown term) or an interrupted rewrite (glossary.json untouched -- re-run
the same command to finish). The epub rebuilds once after changed chapters when
`auto_build_epub` is on (default); pass `--no-build` to skip that rebuild
(use when running many replaces from `review fix`, which always passes it
itself and runs exactly one final epub build at the end). Build failures
are warnings only.

## Whole-book glossary drift (`verify`)

A glossary entry that renders correctly where it was seeded can still be wrong
for the same term used another way elsewhere — and because every later chapter
is translated against that entry, the error propagates forward. `verify` looks
for exactly that:

    uv run scripts/translate.py verify --project . [--out logs/verify.jsonl]

For every chapter that has both a source and a translation:

1. **Deterministic (free).** Match the chapter's *source* against the glossary,
   then check how the *translation* rendered those terms — the same balance rule
   the pipeline's advisory uses, so a term rendered fewer times than
   `max(1, ceil(min_term_coverage × occurrences))` is flagged. This is a
   question-generator, not a verdict: English legitimately repeats nouns less
   than Chinese does.
2. **Model, only on the flagged terms.** For each one, ask whether forcing that
   pinned rendering *in each context the term appears in* produces a mistranslation.
   These calls run on the `verify` provider job, which inherits the
   translator's blocks until you author one, and which arbitrates its own fan-out
   through `consensus_verify.md` (the general reviewer wording tells the merge
   that a pinned rendering is never an error — the opposite of what this asks).

The model stage batches **by term across the whole book**, not by chapter. Drift is
"the same word meaning different things in different contexts", and a per-chapter
call structurally cannot see a chapter that renders a term faithfully contradict
one that doesn't — and a name that recurs through the book would pay the rubric
once per chapter. Each call gets one term plus *contexts*, and a context is a
**block**: a hit's ±2-line window, with windows that overlap or touch merged into one
span, so a line near two hits is read once rather than twice. Source and translation
sit at the **same line numbers**, since index N in one is index N in the other (the
pairing VALIDATE enforces; a chapter whose counts differ is reported and left
unchecked rather than guessed at). Blocks are formed before batching and travel in
book order, and a term whose evidence exceeds one call's 128,000-character payload
cap is split across follow-up calls until every one is covered — a dropped
context is exactly where a contaminating one hides — and the number of calls made is
printed, so an expensive term is never a silent one. The verdict is still per
`(term, chapter)`.

It never rewrites a translated chapter. A **confirmed** term marks its chapter
`needs-review`, which is the existing human review surface and also what makes
it eligible for `retry --failed`; that flip happens only on a model
confirmation, never on a counting hit, so a heuristic can never schedule a
re-translation. The same confirmation also flags the **glossary entry itself** as
contaminated — flipping the chapter fixes the past, but the entry left in place is
what the next chapter is translated against — which is reported on the console
naming the term and every chapter affected. `glossary.json` is *not* written: it
feeds the translator's pinned-terms list, so a flag stored there would change
translation behaviour.

The complete result set is written to `logs/verify.jsonl` — one line per chapter
examined (clean chapters included with empty findings) plus one per contaminated
entry, each tagged `kind` (`chapter` or `contamination`) so the two grains stay
distinguishable. It is the input a later visualization can be built from. Exit 0
when nothing is confirmed, 1 when a chapter is confirmed **or** could not be checked.

It also runs by itself. After `glossary replace | set | merge | retire`, and once
for the whole batch after `review fix`, the same two stages re-check just the
chapters the edited term actually occurs in — the free scope the balance
advisory already computes, so the scan never pays for the whole book and a term
occurring in no chapter costs nothing. It is **advisory**: findings print as
`[warn] verify: ...` and the command still exits 0, so existing automation is
not broken by a cascade being detected.

    uv run scripts/translate.py glossary set --project . --source S \
        --definition D [--no-verify] [--strict]
    uv run scripts/translate.py review fix --project . [--no-verify] [--strict]

`--strict` makes a confirmed cascade exit 1, for a caller that must tell "no
drift" from "drift found"; it governs that exit code and nothing else.
`--no-verify` skips the scan and the flip together. Both are a usage error on
`review glossary` / `review notes`, which change nothing. A confirmed chapter
is flipped to `needs-review` exactly as `verify` flips it, making it eligible
for `retry`; the check never writes `logs/verify.jsonl` — that artifact is the
whole-book result set only the `verify` command produces — and is recorded in
the trace log as a `verify_cascade` event.

When the pipeline's faithfulness gate rejects a translation, it also asks
whether a pinned term is why, since that is a fault fixed in `glossary.json`
rather than by another attempt. The gate is free: the chapter is dismissed
unless it also declined a pinned term the source matched — rendered below the
usage floor, or not at all — so the many rejections unrelated to the glossary
spend nothing. Survivors print `[warn] [CHAPTER_NNNN] glossary
over-binding: forcing '<term>' as '<pinned>' mistranslates this chapter; fix the
glossary entry, not the translation`. Skip it with `--no-verify` on `translate`
/ `retry`.

Run `verify` itself before trusting a long-translated book: the automatic check
only covers the chapters an edit could have reached, while the manual command
scans the whole book.

Translator's notes have their own re-evaluation path: they live in
`notes/<stem>.json` sidecars next to the chapters, never in the chapter
markdown, so re-running the annotator can't disturb chapter prose. Point it
at a chapter range:

    uv run scripts/translate.py tn --project . --chapters 1-5 [--dry-run] [--no-build]

`tn` re-runs the annotator over the range (translated chapters only;
untranslated ones are skipped with a warning) and regenerates each
`notes/<stem>.json` from scratch through the same prompt and dedup as
the pipeline (glossary-aware categorized annotation, low-threshold gate,
within-chapter dedup, cross-chapter gap
rule vs `tn_history.json` — a term annotated within `tn_gap_chapters` in an
earlier chapter stays suppressed — and the same code-enforced
`max_notes_per_chapter` cap: the prompt asks for severity-ordered entries
and the cap truncates after dedup, so the most severe context loss
survives — the survivors are then stored in reading order, ascending by
the note's line index). Discarded candidates — low-threshold, cap overflow, invalid —
are recorded in `notes/<stem>.dropped.json` next to the sidecar (a
review artifact; the epub builder does not read it); the pipeline prints
the same record as `[CHAPTER_NNNN] [ok] notes: K kept (cats); D dropped
(reasons) -> notes/<stem>.dropped.json`. An annotator response of zero
notes for a chapter that has notes is treated as a failed evaluation:
the sidecar and translated markdown are left untouched
(`[tn] <file>: annotator returned 0 notes for a chapter with N note(s) -
keeping existing sidecar`). Chapter prose is never rewritten,
with
one exception: chapters from before the sidecar migration (notes baked into
the markdown as `[^N]` markers + a Translator's Notes section) are cleaned
once, on their first re-evaluation. Afterwards the epub rebuilds
automatically unless `--no-build`. `--dry-run` still makes the annotator
LLM calls but writes nothing (not even the legacy cleanup). Exit 0 success,
1 failed chapters (annotator call or unreadable chapter) or no eligible
chapters in range, 2 usage error.

To audit the notes that already exist (no re-annotation, nothing
rewritten) — flagging notes that fail to earn their place, since the goal
is notes that add context or explain context lost in translation:

    uv run scripts/translate.py review notes --project . \
        [--chapters SPEC] [--batch-size N]

`review notes` audits every chapter with a `notes/<stem>.json` sidecar
in manifest order (`--chapters SPEC` restricts; chapters without sidecars
are skipped silently). Each note's stored line index is re-resolved with
the epub builder's anchor rules; a note whose anchor matches no translated
line becomes a `misanchored` warn deterministically, without a model
call. Every resolvable note is judged in `review_batch_size` batches
(default 40; `--batch-size N` overrides) by the `reviewer` provider
through `templates/notes_review.md`, paired with its translated line, the
line-aligned source line, and the ±2-line target context — a
multi-model `reviewer` array fans each batch out to every model in
parallel and merges via the consensus provider. Judgment kinds:
`restates` (adds nothing the translation doesn't already say),
`overexplains` (common knowledge or inferable from context — fails the
comprehension threshold), `wrong` (misexplains the source term),
`misanchored` (rides the wrong line). Advisory only: exit 0 regardless of
finding count, no `--fix` (passing one is a usage error, exit 2, as are
`--batch-size` < 1, a bad `--chapters` spec, and any other flag that
does not apply to the subject --
`[FAIL] --<flag> does not apply to 'review <subject>'`), and the report it writes (same
`review_report_path` file as `review glossary`, same per-run overwrite —
a notes run replaces a previous glossary report) carries no
`- Command:` bullets; fixes are hand edits to `notes/<stem>.json`
(delete the note, reword it, or re-attach it to the right line). The
report footer carries the caveat: hand-edited sidecars are overwritten if
the `tn` re-check command later regenerates that chapter's notes. Console:
`[notes] reviewing batch i/n`, then `[ok] review notes: N findings
(restates X, overexplains Y, wrong Z, misanchored W) -> <report path>`,
plus a `[warn]` hint when N > 0 that fixes are hand edits to
`notes/<stem>.json`; a project with no sidecars prints `[ok] no chapter
notes found - nothing to review` (genuinely no sidecars -- when chapters
existed but all were skipped, `[warn] no chapter notes reviewed: N
chapter(s) skipped (see failures above)` prints instead). Commits
`review: notes audit`.

## Bulk review fixes

`review glossary` may leave dozens of machine-determinable findings
behind (every `mistranslation` / `wrong_language` / `collision` /
`definition` / `category` finding with a suggestion, plus heuristic
duplicate / variant collisions with structured merge data and mundane
terms to retire). Applying them one at a time by hand or by an agent is
tedious and prone to drift. For the offline path:

    uv run scripts/translate.py review fix --glossary review-report.md \
        [--dry-run] [--stale-ok] [--exit-on-error]

`review fix` parses every `- Command:` bullet in the report's
`Machine-applicable` section and runs each as a subprocess (`glossary
replace | set | merge | retire`), in order; it commits nothing itself --
each spawned glossary subcommand commits its own action.
Commands are pre-validated: a
`glossary replace` / `set --translation` whose suggested value contains
source-script characters
for a CJK-source entry is skipped in-process (`[review fix] skipped [N]:
suggestion not in target language`) and counted as needing a decision --
the same guard `review glossary --fix` enforces. So is a hand-written
`glossary set` command whose `--category` value is outside the category
vocabulary (`[review fix] skipped [N]: unknown category '<value>' (must
be one of: place, person, org, skill, technique, level, state, item,
honorific, unit, other) (<command line>)`). So is a Command bullet
carrying `--project` in either form (`[review fix] skipped [N]: command
overrides --project`) -- the executor always prepends its own `--project`,
and one smuggled into a hand-edited report would silently retarget the
command. Conflicts are keyed per field, not per verb: `replace` shares
`set --translation`'s key (both rewrite the translation), a multi-field
`set` claims every field it writes, and a command naming a variant
collides with one naming the canonical source -- the first queued wins,
and a later command conflicting on any claimed key is skipped
(`[review fix] skipped [N]: conflicting command for '<source>' (already
queued)`). Exit codes: 0 on full
success or full no-op, 1 if any command failed (continues past failures
by default; `--exit-on-error` to stop at the first) or the report was
refused as stale (`--stale-ok` overrides), 2 on a
missing/unreadable report or a report with no machine-applicable
commands. `--dry-run` prints each command with its
finding index — annotating `SKIP` on commands the real run would skip
(an invalid suggestion, an unknown `--category`, a smuggled `--project`,
or a conflict with an earlier command) — plus a one-line summary (`N
command(s), M would be skipped (invalid or conflicting), K finding(s)
need a decision`, skip count only when nonzero) and applies nothing. The `- Command:` bullet is the contract: `write_report()` emits
it on every finding whose fix is fully determined by its structured
fields; the closed vocabulary is documented in
`references/file-formats.md` (per-finding `glossary replace` for
mistranslation / wrong_language / collision with a suggestion; `glossary
set --definition` / `--category` for definition / category findings with
a suggestion; `glossary set --remove-variant` for heuristic variants;
`glossary merge --keep ... --remove ...` for heuristic duplicates;
`glossary retire --source S` for mundane findings).
Delete any `- Command:` bullet to veto that finding; legacy reports in the
pre-split format (no frontmatter, findings grouped by severity, without
`- Command:` lines, and the old `- Command:` header that records the
generating command) are synthesized on the fly from the structured parts
alone -- no `review glossary` re-run needed. After applying, one
final `build-epub` runs when chapters changed and `auto_build_epub` is on;
the `- Command:` lines in the report never carry `--no-build`, so they
remain human-copyable.

The batch-flow subcommands:

    uv run scripts/translate.py glossary set --project . --source S \
        [--translation T] [--definition D] [--category C]
        [--add-variant V] [--remove-variant V]
        [--alt-translations "A,B"] [--add-alt A] [--remove-alt A]
    uv run scripts/translate.py glossary merge --project . --keep K --remove R
    uv run scripts/translate.py glossary retire --project . --source X
    uv run scripts/translate.py glossary search --project . TERM \
        [--max-distance N]
    uv run scripts/translate.py glossary count --project . TERM \
        [--variants "A,B"] [--chapters SPEC] [--min N]
    uv run scripts/translate.py glossary expand --project . --chapters SPEC

`glossary set` applies any combination of `--translation`, `--definition`,
`--category`, `--add-variant` / `--remove-variant`,
`--alt-translations` / `--add-alt` / `--remove-alt` atomically -- one save,
all-or-nothing -- and is idempotent (exit 0 when nothing actually
changed; the changeless run prints `[glossary] noop: <detail>`);
`--category` is whitelisted against the same list `apply_fixes`
uses, `--translation` is CJK-checked against the source like `apply_fixes`
(definitions may legitimately quote CJK terms and are stored as-is).
Assigning `--category unit` to an entry with a non-empty translation
warns `[warn] glossary: '<source>' has a translation but category 'unit'
(guide-only: balance checks skip it)`.
`--alt-translations "A,B"` REPLACES the existing list;
`--add-alt` / `--remove-alt` edit it in place.

`glossary merge --keep K --remove R` transfers `variants` /
`alt_translations` / `definition` from R to K (definition only fills K
when K's is empty; a definition arriving for a K that already has one is
discarded with `[warn] glossary: definition from '<removed>' discarded
('<kept>' already has one)`), appends R to the top-level `retired` list, and
removes R from `terms` -- idem-potent (re-running with an already-retired
R, canonical source or variant spelling, is a clean no-op exit 0; the
supplied spelling is recorded in `retired` alongside the canonical
source). The kept entry's `translation` / `category` / `origin` /
`first_seen_chapter` are preserved.

`glossary retire --source X` is a thin wrapper over `glossary.retire()`
for a single source; X matches by source or variants, and the entry's
canonical source is what gets recorded in `retired`. Re-running with
the entry's canonical source prints `[glossary] noop: already retired: X`
and exits 0; re-running with a variant spelling of an already-retired entry
is also a clean no-op (exit 0) -- the supplied spelling is recorded in
`retired` alongside the canonical source.

`glossary replace` accepts `--no-build` to skip the post-success epub
build for batch callers (the replace behavior itself is unchanged), and
`--no-verify` / `--strict` to govern the automatic drift check every glossary
verb now runs.

`glossary search TERM` is the read-only lookup that pairs with the editing
subcommands: it matches TERM case-insensitively against every entry's
`source`, `variants`, `translation`, and `alt_translations` (both sides) --
substring containment always hits, and Levenshtein within `--max-distance`
(default: config `fuzzy_max_distance`; `0` = substring only) matches whole
values or single words with
no separator special-casing (`grand elder` finds `grand-elder`). Retired
matches print `[glossary] retired match: ...` info lines. Exit 0 with
matches, 1 none, 2 error.

`glossary expand --chapters SPEC` re-runs the GLOSSARY_EXPAND pass for
already-translated chapters — the repair path when an in-pipeline expansion
failed (that stage only warns) or a rate-limited run skipped it. It reads the
source + existing translation, applies the same occurrence gate and merge
logic as the pipeline, and saves `glossary.json`; translated text is never
rewritten. Chapters without a `translated/` file are skipped, and a provider
outage still aborts the command (exit 4) so it can resume.

`glossary count TERM` is the read-only significance check: it counts
non-overlapping occurrences of TERM plus any `--variants` (comma-separated)
across the source chapters -- matched longest-first, so a nickname inside a
full name counts once -- and prints a per-chapter breakdown.
`--chapters SPEC` restricts the count with the same SPEC semantics as
`translate --chapters`; `--min N` overrides the threshold (default: the
`min_term_occurrences` config key). Exit 0 at or above the threshold, 1
below it (`[warn] '<term>' is below the significance threshold: <total> <
<min>`), 2 usage error.

## Shipping

    uv run scripts/translate.py build-epub --project .

Validates with epubcheck via Docker (`--skip-check` to skip) and writes the
book into `export/`. During `translate`/`retry` batches the epub also
refreshes automatically: a background build runs after every translated
chapter (serialized; triggers arriving mid-build coalesce) and a final
build at batch end guarantees the finished epub includes every chapter --
`export/` always holds a current epub (epubcheck-validated when Docker is
available), so the manual command is
only needed for one-off builds. Auto-build failures are warnings only --
a stalled build is killed after 360s (the kill takes the builder's whole
process tree, which reaches the docker CLI and its children, but the
daemon-side epubcheck container is not the builder's child and may run
to completion -- docker's `--rm` reaps it; a kill that itself fails or a
builder that survives it warns `[warn] epub auto-build: failed to kill
builder (taskkill: <error>) - it may still be running` / `[warn] epub
auto-build builder survived the kill - it may still be running` instead
of raising, and a confirmed kill sweeps the dead build's leftover
`export/*.epub.<pid>.tmp` with `[warn] removed N stale epub temp file(s)
left by the killed build`), a failed child prints
`[warn] epub auto-build failed, exit <code> (after <reason>) - see
logs/epub-build.log`, a Ctrl-C interrupt prints
`[warn] epub auto-build interrupted`, and with epubcheck unavailable the
rebuild is skipped with `[warn] epub auto-build could not run (epubcheck
unavailable) - skipping validation`, and a finalize that waits out its
budget prints `[warn] epub auto-build finalize waited <n>s for the builder
to exit`; details land in
`logs/epub-build.log`.

## Tuning (config.json)

- `providers` -- endpoint and model per job: `translator`, `glossary`,
  `reviewer`, `annotator`, `recap`, `profile`, `characters`,
  `consensus`. The `characters` job extracts the per-chapter character sheet
  and, unlike every other job, inherits the GLOSSARY job's blocks when
  unauthored. The `recap` job
  generates the rolling story-so-far recap (one cheap call per translated
  chapter; a small model is a good fit). Each job's value is an array of
  provider blocks (a bare block object is the legacy single-model shape
  and loads unchanged); two or more blocks run multi-model consensus --
  every prompt fans out to all the job's models in parallel and one
  arbitrator call merges the candidates into the final
  response under the task's own JSON schema. The `consensus` job itself
  is exactly one block (omitted, it defaults to the translator's first
  block — that block's settings win, with temperature 0.2 filling what it
  leaves unset); any other omitted job inherits the
  translator's whole array, each element onto the job's own defaults.

  **The arbitrator can be per job** (v015). Add an optional
  `consensus_<job>` sibling key — `consensus_translator`,
  `consensus_annotator`, `consensus_glossary`, … — and that job's merge uses it
  instead of the global `consensus`:

  ```json
  "providers": {
    "translator": [{"base_url": "...", "model": "m1"},
                   {"base_url": "...", "model": "m2"}],
    "consensus":  {"base_url": "...", "model": "flagship"},
    "consensus_translator": {"model": "big-context-arbiter"},
    "consensus_annotator":  {"model": "cheap-fast-arbiter"}
  }
  ```

  Each partial block merges key-wise onto the resolved global block, so the
  examples above name only a model and keep the global's endpoint and auth — a
  partial override never re-points a working provider. A key you do NOT write
  resolves to the global block unchanged, so existing projects are unaffected.
  The tradeoff the feature exists to remove: one arbitrator has to be strong
  enough for the chapter merge *and* cheap enough for the notes merge, which is
  usually neither. `ping` reports each in-force arbitrator as
  `[ok] consensus(translator) <url> -> <model>`.

  **`consensus` is required as soon as anything fans out.** A config with two
  or more blocks in any job and no `providers.consensus` is refused at load
  (exit 2), because the arbitrator would otherwise be silently derived from
  `providers.translator[0]` — one of the models it is judging. If nothing fans
  out, no `consensus` is needed. The same one rule covers the old
  `consensus_translator`-without-`consensus` trap, so a typo'd or partial
  setup fails loudly instead of routing a paid merge somewhere you did not
  choose.

  **A failed provider call stops the run.** Availability failures are
  resumable; permanent refusals are not. Any call that fails after its retries
  prints one `[FAIL]` line and stops the run instead of falling back to a
  surviving candidate or a lone one — a chapter built from whichever model
  happened to answer is not the chapter you configured, and the old fallback
  lost the multi-model merge silently behind a `[warn]`. Two exit lanes: a code
  the provider itself calls irrecoverable (Z.AI auth / no balance / invalid
  parameter / filtered content — matched by the response body's `error.code`,
  never by message text) fails on the first response with **exit 3**; a
  `429`/`5xx`/connection failure that outlasts the retry ladder is
  *resumable* and exits **4** after saving chapter state. The ladder honors
  `Retry-After` and `X-RateLimit-Reset` (waiting up to
  `retry.max_wait_seconds`; a reset further out aborts at once and reports
  `retry_after_s=N`), so a rate-limited free tier resumes where it stopped
  instead of burning the chapter's gate attempts. Tune it with the top-level
  `retry` object — `max_attempts`, `backoff_seconds`, `max_wait_seconds`,
  `jitter`, `respect_retry_after` (see `references/file-formats.md` § Exit
  codes). `ping` names the code, so a wrong URL is distinguishable from an
  empty balance. Non-provider errors are unaffected — a missing template or
  unfilled placeholder is still exit 2.
  Two translator models:

      "translator": [
        { "base_url": "http://100.85.218.125:8888/v1", "model": null,
          "temperature": 0.7, "top_p": 1.0, "max_tokens": 65536, "thinking": false },
        { "base_url": "http://100.85.218.125:8889/v1", "model": "Qwen3-235B-A22B",
          "temperature": 0.7, "top_p": 1.0, "max_tokens": 65536, "thinking": false }
      ]

  A block may also carry `max_tokens_limit`: its provider's HARD ceiling (Z.AI
  refuses anything above 131072), as distinct from `max_tokens`, which is the
  budget that block asks for. It matters because the consensus merge is the one
  call sent past a block's own `max_tokens` — a merge is raised to
  `max(task cap, block cap)` so a small arbitrator can still combine large
  candidates — so a block whose `max_tokens` happens to be its provider's real
  wall gets sent the task cap instead, fails, and — as of v014 — stops the run
  rather than degrading to a single candidate. Present, `max_tokens_limit`
  bounds every call to the block,
  merge included, and feeds the packing budget so a chapter is never sized for a
  response the provider will truncate. It never raises a block: the effective
  cap is `min(max_tokens, max_tokens_limit)`, so a limit above `max_tokens`
  does nothing. It bounds the `max_tokens` field only — a provider honoring
  `extra_body.max_completion_tokens` is outside it.
- Temperature and `top_p` per provider. The translator defaults to
  temperature 0.7 and `top_p` 1.0 per the Hy-MT2 model card -- tune to
  taste.
- `thinking` per provider (default false) maps to sglang
  `chat_template_kwargs.enable_thinking`; set true per job for
  hybrid-thinking experiments. Symptom of thinking-on: ~minutes-long
  calls returning empty content. This flag is **sglang-only and is ignored
  by hosted providers** — a hosted reasoning model (e.g. MiniMax
  `M3.1-Flash-Preview`) thinks at full depth regardless and can spend an
  entire 64k budget without emitting a single character. Bound it through
  `extra_body` instead: `reasoning_effort` (default is `max`, which is
  non-terminating on a full chapter), or `thinking: {type: "disabled"}`
  for models that accept it. See `config.local.EXAMPLES.md`.
- Hosted providers: any job can point at a 3rd-party OpenAI-compatible
  endpoint (e.g. put `reviewer` on GLM via `base_url`/`model`) with
  `api_key_env` (name of an environment variable holding the key --
  preferred) or `api_key` (inline) for `Authorization: Bearer` auth. The
  key never appears in trace logs. `base_url` handling: bare origins get
  `/v1` appended; a base with a real path (e.g.
  `https://api.z.ai/api/paas/v4`) is trusted exactly as written.
  `extra_body` on a provider block merges provider-specific parameters
  verbatim into the request body (after the known knobs, before
  `response_format`; not sent by ping's minimal probe). A block may
  declare `protocol: "anthropic"` to speak the native Messages API
  instead (bare-origin `base_url`, guided JSON via `output_config`,
  sampling knobs via `extra_body`); the default is `"openai"`.

- Don't want to re-enter the same settings for every new novel? Keep them
  in `config.local.json` beside the skill's `scripts/` directory (gitignored,
  any subset of `config.json`'s keys). Every command resolves through it --
  code defaults, then `config.local.json`, then the project's own
  `config.json`, each overwriting the one below -- and
  `sync-config --project .` prints what a project resolves to; see
  the setup section above and `references/file-formats.md`.
- Thresholds: `min_term_coverage` (advisory usage floor; a term with >= 2
  source occurrences and zero renderings becomes a drift signal for the
  FAITH reviewer), `tn_gap_chapters`, `max_attempts`,
  `translate_max_output_tokens` (the per-call output CEILING and the packing
  budget: the whole chapter goes in one call while its expected output
  fits `floor(0.8 × pack_cap) − 256`, and longer
  chapters split into parts that each fit that budget. Since v012
  `pack_cap` is `min(ceiling, the smallest EFFECTIVE cap across the
  translator's blocks)` — a block's effective cap being
  `min(max_tokens, max_tokens_limit)` — so no model in the array truncates its
  part, and each block is SENT
  `min(ceiling, its own effective cap)` — a block's `max_tokens` is a hard
  provider limit the pipeline may lower but never raise, so a block below the
  ceiling wins and that is a supported configuration, not a defect; a
  truncating part retries once at `max(ceiling, ~1.5x pack_cap)` bounded by the
  smallest block, which never drops below the first attempt's cap; a translator
  block below 8192 cannot be packed into at all and warns; a
  single line too big for even that fails fast with
  feedback to split or shorten it), `style_sample_chapters` / `style_sample_chars`
  (only used by `--style auto`), `contextual_glossary_cap`,
  `contextual_characters_cap` (default 30 — cap on the injected
  `[Character Voices]` block), and `context_prev_chapters` / `context_next_chapters` (default 1 / 1; 0 = off) —
  how many neighboring chapters in manifest order ride the TRANSLATE and
  FAITH prompts as `[Reference Chapters]` (source body, plus the translated
  body whenever one exists) so the model sees the prose at the chapter seam
  and what comes next; neighbors are reference only and never translated.
- Targeted patching: `patch_max_fraction` (default 0.15) -- the largest
  share of a chapter's non-empty source lines a faithfulness rejection may
  be patched on; `patch_max_lines` (default 8) -- the most lines one patch
  may re-translate; `patch_context_window` (default 3) -- read-only context
  on each side of a patched line, counted in non-empty lines (blank lines in
  between are shown too, at most 3× that many lines per side);
  `patch_max_attempts` (default 2) --
  patches per full translation attempt. Any of `patch_max_fraction`,
  `patch_max_lines` or `patch_max_attempts` at 0 turns patching off (a
  chapter resumed at a pending patch then escalates it as `disabled` and
  takes the full retry). The keys
  and the patch prompts (`translation_patch.md`, `consensus_patch.md`)
  reach an existing project through the overlay layers on its next run;
  nothing in the project needs rewriting.
- `retry` (object) -- the per-call transport ladder:
  `max_attempts` (default 4), `backoff_seconds` (default `[5, 30, 120]`),
  `max_wait_seconds` (default 300), `jitter` (default 0.25), and
  `respect_retry_after` (default true). Distinct from `max_attempts`, which
  is the whole-chapter gate budget. Honors `Retry-After` /
  `X-RateLimit-Reset`; see references/file-formats.md § Exit codes for the
  resumable exit-4 lane.
- `tn_keep_low_confidence` (default false) — keep notes the annotator
  self-assessed as `threshold: "low"` instead of dropping them.
- `auto_build_epub` (default true) -- rebuild the epub in the background
  after every translated chapter during `translate`/`retry` (serialized,
  coalescing), with a guaranteed final build at batch end; set false to
  build only via `build-epub`.
- `glossary_auto_cleanup` (default true) -- when balance drift signals
  are flagged (advisory), one glossary-model call judges each term:
  mundane terms are retired from `glossary.json` (never re-added;
  deferred until the translation passes the faithfulness gate) while
  kept signals go to the faithfulness reviewer; set false to disable the
  retirement.
- `characters_enabled` (default true) -- the per-chapter character voice
  sheet: a contextual `[Character Voices]` block in the TRANSLATE/PATCH/FAITH
  prompts plus one advisory extraction call after the chapter is accepted;
  set false to disable it entirely (no CHARACTER_UPDATE stage, no characters
  call, no block, and `characters.json` is never read).
- `git_commits` (default true) -- commit every mutating action to the
  project's git repo (created by `init`, backfilled by migrate v003); set
  false to keep a project un-versioned.
- `fuzzy_max_distance` (default 2) -- Levenshtein tolerance for word
  matches in the balance check; also the default for
  `glossary search --max-distance`.
- `max_new_terms_per_chapter` (default 15) -- cap on new glossary terms
  proposed per chapter.
- `max_character_updates` (default 15) -- cap on character-sheet rows one
  chapter's extraction may apply; a row beyond it is skipped with a reason.
- `min_term_occurrences` (default 3) -- minimum novel-wide occurrences
  for glossary expansion to add a brand-new term (0 disables the gate);
  also the default threshold for `glossary count`.
- `max_notes_per_chapter` (default 10) -- cap on translator's notes
  generated per chapter, enforced in code after dedup (the annotator
  returns severity-ordered entries, so the cut tail is the least severe
  context loss; discards land in `notes/<stem>.dropped.json`). Severity
  only picks which notes survive the cap: the kept notes are stored in
  reading order, ascending by the note's line index.
- `review_batch_size` (default 40) -- entries per `review glossary` /
  `review notes` model review call; `--batch-size N` overrides it for one
  run.
- `review_report_path` (default `review-report.md`) -- filename of the
  advisory review report, relative to the project dir; written by
  `review glossary` / `review notes` (whichever ran last owns the file),
  read back by `review fix`.

Every file schema (manifest, chapter state, glossary, notes, novel_info)
is documented in `references/file-formats.md`.
## Debugging

Every run writes **two tiers** of trace logs under `logs/`. Each event belongs
to exactly one tier, and the tiers never mix.

**Tier 1 — orchestration** (`logs/run-<run_id>.jsonl`): what happened in this
run. `run_start`, `chapter_start`, `stage` (each stage with
`phase: begin|end`, `attempt`, `round` and `elapsed_s`), `gate` (the verdict
plus its *complete* reason list, and its `round`), `degraded`, `attempt`,
`attempt_failed`, `balance_advisory`, `glossary_cleanup`, `patch_applied`
(`chapter`, `attempt`, `patch`, `target_lines`, `fraction`),
`patch_resolved` (`chapter`, `attempt`, `patches` -- FAITH passed a patched
draft; no console line), `patch_escalated` (`chapter`, `attempt`, `reason`
-- `malformed`, `index_mismatch`, `empty_line`, `unchanged`, `error`,
`faith_error`, `untargetable`, `whipsaw`, `disabled`, `exhausted` or
`validate` -- plus a `detail` when there is one; exactly one per full
attempt that entered PATCH and did not pass), `fatal` (a patch call's
failed fan-out logs it with `"fatal": false` and `"arbitration": "patch"`:
only a provider refusal or exhaustion stops the run, anything else
escalates the patch as `error`), and one `llm_call`
metadata summary per model call (`model`, `usage`, `finish_reason`,
`elapsed_s`, `error`; a patch call's also carries `"arbitration":
"patch"`). `round` is 0 on an attempt's first pass and k after its k-th
patch, so the re-run VALIDATE/BALANCE/FAITH of a patched chapter each get
their own span. Tier 1 never carries a prompt or a response, so the
timeline can't grow a body by accident.

**Tier 2 — model IO, per chapter**
(`logs/chapters/CHAPTER_NNNN/run-<run_id>.jsonl`): what the models were given
and said for one chapter. `llm_request` (params + full prompt, written before
the call) and `llm_response` (raw response, finish_reason, usage, timing),
paired by `call_id`; a call that hits the 400 fallback (a retry without the
guided schema -- `response_format` on the openai protocol, `output_config`
on the anthropic protocol) adds one extra `llm_request` line for the retried request.
A multi-model job's fan-out logs one request/response pair per candidate (meta
`{"job": <job>, "candidate": i, "candidates": n}`, i 1-based) plus the
consensus call (meta `{"job": "consensus", "consensus_for": <job>}`), so a job
with N models in its array makes N + 1 calls per task where the single-model
pipeline makes one. A targeted patch is a `translator` task like any other,
and every log line it writes adds `"arbitration": "patch"` to that meta. Tier 2
also carries the pipeline's own reading of individual model outputs: `chunk`
(per-part bounds and outcome), `result` (the verdict it accepted -- a
rejection's with its line-anchored `issues` -- the terms it proposed, the
notes it kept) and `feedback` (the complete accumulated reason history).

A tier-2 event with **no** chapter — `profile`, the `review` passes — lands in
the project bucket `logs/project/`.

`run_id` is `YYYYMMDD-HHMMSS-<command>-<pid>`, computed once per project, so
every bucket of one run shares it and the tiers join.

Each bucket also has an **append-only `index.jsonl`** (never pruned): an
`open` line with no matching `close` marks the invocation that died. And each
chapter gets a **`report.md`** — header, stage timeline (one row per stage,
attempt and patch round), gate verdicts, call
table — written metadata-only at `chapter_end` and regenerable with
`translate logs <chapter> --report [--io]`.

The project as a whole gets **`logs/report.html`**, refreshed automatically at
the end of every run and rebuildable with `translate logs --html`: one
self-contained page assembling every retained log — a per-chapter ledger of
stage durations tinted by outcome, token spend per job and per model, gate
verdicts, the unclosed-run crash signal, a `Targeted patches: A applied, R
resolved, E escalated (hit-rate X%)` line whenever the run patched anything
(X = resolved ÷ (resolved + escalated), `n/a` while both are 0), the epub
build history, and a **call
ledger** covering every model call of every chapter's latest run. Clicking a
call expands its prompt and its parsed response (a source-vs-translation
side-by-side for translation, tables for glossary terms and notes, a badge for
a review verdict). Bodies are always embedded and uncapped. No network
requests, no CDN, and no external reference of any kind — the stylesheet and
script live in the skill's `assets/dashboard/` and are inlined at render time,
so one report file can be archived or emailed on its own.

The same write also drops **`logs/report.json`**: the data behind the page, in
the same shape, so two runs can be diffed without opening either page. Both
files are derived and gitignored — delete either and the next dashboard run
rebuilds it.

### Reading the logs

```bash
uv run scripts/translate.py logs                 # newest run's orchestration timeline
uv run scripts/translate.py logs 7               # one chapter's model IO
uv run scripts/translate.py logs --list           # run ids, command, start, chapter count
uv run scripts/translate.py logs --run 20261007   # exact id or unique prefix
uv run scripts/translate.py logs 7 --json --no-io # JSON objects on stdout, nothing else
uv run scripts/translate.py logs 7 --report --io  # regenerate report.md with bodies
uv run scripts/translate.py logs --html           # whole-project dashboard
```

Exit 0 printed something, 1 nothing found (or, with `--html`, the dashboard
could not be written), 2 a bad spec or `--run` value.
`references/maintenance.md` has the full flag reference.

### Tuning

| key | default | effect |
|---|---|---|
| `log_orchestration` | `true` | `false` removes the tier-1 run file only |
| `log_llm` | `true` | `false` removes `llm_request`/`llm_response` only — `result`/`chunk`/`feedback` and both indexes stay |
| `log_prompt_bodies` | `true` | `false` keeps the call accountable (`finish_reason`, `usage`, `elapsed_s`, `error`) and records `prompt_chars`/`response_chars` instead of the text |
| `log_llm_keep_runs` | `10` | retention for `logs/` and `logs/project/` |
| `log_chapter_keep_runs` | `3` | retention per chapter directory, independent of every other chapter |

Retention prunes each bucket by modification time and matches the
`run-<id>.jsonl` name shape only, so `index.jsonl`, `report.md` and
`epub-build.log` are never touched. Call and token counters accumulate before
gating, so `chapter_end`/`run_end` still report real totals with either switch
off. `logs/llm-*.jsonl` files written before v11 are never listed, matched or
pruned.

Other command-level events (`glossary_review` with entries/batches/findings,
`notes_review`, `review_fix`) are single tier-1 summary events, one per run.

The console is a summary, the logs are truth.

Background epub builds append their output (including epubcheck results) to
`logs/epub-build.log`, with `=== epub build after CHAPTER_NNNN.md | timestamp ===`
separators between builds.

Because every mutating action is committed (see the `git_commits` config
key), `git log`, `git show`, and `git checkout <sha> -- <file>` work as
project history and undo -- each commit subject names the action that
produced it.

