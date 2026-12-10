---
name: novel-translator
description: Multi-pass CJK novel translation orchestrator. Scaffolds translation projects, seeds and grows a term glossary, translates chapters through a staged pipeline (line-indexed JSON translation, advisory glossary-balance signals with a model faithfulness gate, deduplicated translation notes) against a self-hosted sglang/OpenAI-compatible endpoint or any Anthropic-compatible endpoint (each provider block declares its wire protocol), reviews glossary and translation-note quality, and exports epub3 ebooks validated with epubcheck. Use whenever the user mentions translating novels or web-novel chapters, setting up or resuming a translation project, downloading or scraping a novel from the web to set up a translation project, translation glossaries, glossary quality, translation notes, re-evaluating or auditing translator's notes, or building/fixing translated epubs — even for casual asks like "translate the next few chapters", "review the glossary", "recheck the translation notes", or "rebuild the epub".
---

# Novel Translator

Orchestrates translation of CJK (currently Chinese) novel chapters into
English through a self-hosted sglang endpoint, keeping terminology consistent
across hundreds of chapters via a growing glossary, attaching deduplicated
translation notes, and exporting epub3 ebooks.

Everything runs through one CLI (self-contained via uv, no venv setup needed):

```bash
SCRIPT="<this skill's directory>/scripts/translate.py"
uv run "$SCRIPT" <subcommand> --project <project-dir>   # --project defaults to cwd
```

Read `references/file-formats.md` before editing any project file by hand —
it defines every schema (glossary, manifest, state files, translated-chapter
markdown contract).

Read `references/cli.md` for the command surface itself — every subcommand
(including the nested `glossary` actions), every flag with its default and
requiredness, and the shared exit codes. It is **generated** from
`scripts/translate.py`'s argparse tree by `scripts/gen_cli_doc.py`, so it is
never restated below; the sections here cover what each command *does*.

## Prerequisites

- `uv` on PATH (scripts declare their dependencies inline via PEP 723).
- Docker with an image named `epubcheck` (optional — validates built
  epubs; without it the epubcheck step is skipped with a warning and
  builds still succeed).
- The sglang endpoint reachable (check with `uv run "$SCRIPT" ping`).

## Project lifecycle

### 1. Acquire and prepare source material

Two ways source chapters arrive:

- **Files provided**: the user hands you `source/CHAPTER_NNNN.md` files
  (exactly 4 zero-padded digits, no suffix). Any other shape is not
  discovered — but `init`/`sync`
  print a `[warn]` naming each ignored file and why, so read that output
  before reporting a chapter count back to the user.
  Frontmatter is optional - `init` backfills `novel_title`/`author`/
  `source_url` and derives `chapter_title` from the first body line. Never
  renumber or rename chapter files; the pipeline depends on the naming
  scheme.
- **URL given (the common case)**: scrape the table of contents for the
  ordered chapter list, fetch each chapter with the environment's web
  tooling (e.g. firecrawl), and write UTF-8 `source/CHAPTER_NNNN.md` files
  - one paragraph per physical line, per-chapter frontmatter with
  `chapter_title` + `source_url` when the site provides them - then `init`.
  For long novels, work in batches: init on the first batch, then after
  each new batch run `sync` (see below) and `translate --next N`.

Full conversion rules, naming pitfalls, and a verification checklist are in
`references/ingestion.md` - read it before ingesting from a URL.

### 2. Initialize (`init`)

```bash
uv run "$SCRIPT" init --project . \
  --title "凡人修仙传" --author "忘语" \
  --source-url "https://example.com/novel" \
  --source-lang zh --target-lang en \
  --tags "xianxia,cultivation" \
  --api-base "https://api.example.com/v1"
```

Omit `--api-base` to leave the endpoint to `config.local.json` (below); it
defaults to no endpoint at all, so a machine with no overlay must pass it.

Creates the folder structure, `config.json`, `novel_info.json`,
`chapters.json`, empty `glossary.json`/`characters.json`/`tn_history.json` (on a fresh init or
under `--force`), an empty `templates/`
over the skill's own prompts (nothing is copied into it — drop a file there to
override one), backfills frontmatter on bare source chapters,
scrapes a cover from the source URL (`og:image`) or generates one (title on a
gradient background) into `covers/cover.jpg`, copies the chosen **style
guide** to `style.md` (preset-based, zero LLM calls; see below), and seeds
the glossary from the
skill's catalogues: every catalogue term appearing ≥ `seed_min_count`
(default 3) times across all source chapters is added. It also turns the
project directory into a git repository (console
`[git] initialized repository`) and makes the initial
`init: scaffold project` commit -- the bare chapters, taken before any
rewrite -- followed by `init: backfill and seed` once the frontmatter,
manifest and glossary are in place; every later mutating action commits too
(subject table in `references/file-formats.md` § Git history). On a
machine without git, init still succeeds but prints
`[warn] git not found; project history disabled`, and in a project dir
that is already a repository the skill did not create — no
`.git/novel-translator-managed` marker, and a `.gitignore` that is not the
skill's rules alone — commits are skipped, with one
`[warn] git: skipping commits - ...` line per run (details in
file-formats.md § Git history).
Refuses to overwrite an existing project unless `--force`; the
`glossary.json`/`characters.json`/`tn_history.json`/`story_state.json` reset
happens only under `--force` (resetting the first three to empty and deleting
`story_state.json`; the per-chapter `notes/` sidecars survive with their
translated chapters). Re-running `init` without `--force` on a directory
whose `config.json` was deleted preserves all four files and prints
`[init] preserving existing glossary.json, characters.json,
tn_history.json, and story_state.json (pass --force to reset)`.
`characters.json` is part of the state predicate that decides preserve-vs-reset,
so a project holding ONLY a character sheet is preserved rather than reset.

Optional: `--cover-url` to point at a cover image directly.

If the skill ships a `config.local.json` (it is gitignored, so you will only
ever have one if you created it), every command resolves through it
automatically — your endpoint, model and auth reach every project without
retyping them, and it is never copied into a project's `config.json`, so
editing it changes every project's behaviour at once. The project's own keys
always win over the overlay. Nothing changes when the file is absent; a
malformed one fails the command with exit 2 rather than silently leaving you
on the wrong endpoint — the only commands that tolerate an *unreadable* config
are the file-only upkeep ones (`review fix`, `util replace`, `glossary
replace|search|count`), and only when the project has no `config.json` at all.
With no `--api-base` at `init` and no overlay, `init` refuses before writing
anything rather than leaving a half-built project. See `sync-config` below to
inspect the resolution.

Downloading more chapters later? Drop them in `source/` and run
`uv run "$SCRIPT" sync --project .` - it re-scans `source/`, repairs the
source chapters that carry a site's fused heading or a duplicated opening
block (never a chapter that already has a translation - that one is
reported), backfills their frontmatter, and rebuilds `chapters.json`
(added/removed chapters reported; statuses and titles preserved) without
touching glossary.json or tn_history.json. It also writes what the book
is missing to `logs/completeness.json` and prints it: how many chapters
the source says the book has against how many the project holds, which
positions the source has not published, and which chapters look cut
short. Exit 0, no LLM calls; a sync that changed anything commits
`sync: rescan source`; run it after every download batch.

### Sharing settings across projects (`sync-config`)

```bash
uv run "$SCRIPT" sync-config --project .
```

**Reports** what this project resolves to across its three layers — the code
defaults, then the skill's `config.local.json`, then the project's own
`config.json`, each overwriting the one below key-wise — and writes nothing:

```
[ok] config.local.json: 3 key(s) resolve from the overlay (config.json is not modified)
[ok] translator https://api.minimax.io/v1 model=MiniMax-M3
...
[ok] layers: code defaults <- config.local.json <- config.json
```

Use it to see which layer is answering for which key. Exit 0 on success or when
there is no overlay (`[ok] no local config at ... - nothing to sync`); exit 2
when the overlay is unreadable/malformed, the project has no `config.json`, or
the layers resolve no usable config. Nothing is committed — there is nothing to
commit.

Merge rules worth knowing: scalars and objects merge key-by-key, but a
`providers.<job>` given as an **array** replaces that job's blocks
wholesale, while a single block **object** merges into every existing block.
So `{"providers": {"translator": {"model": "x"}}}` re-points only the model
and keeps the endpoint below it, while a full array replaces the whole job
(this is how a different endpoint gets swapped in) — which is why an overlay's
endpoint cannot override a project that authored an array of its own. The
overlay may not carry `version` — that stamp belongs to `init`/`migrate` alone
and is rejected if present.

**`base_url` is required.** Every provider block must resolve a non-empty
endpoint from `config.local.json` or the project; the shipped defaults no
longer carry one, so a config that resolves none is refused at load with the
job named (`[FAIL] cannot read config.json: providers.translator resolves no
base_url: ...`, exit 2) instead of failing at the first API call. A project
inited without `--api-base` gets its endpoint from the overlay.

**Secrets:** an inline `"api_key": "sk-..."` in the overlay stays in that
file and is never copied into a project, so it cannot reach a project
repository — `init` and `sync-config` still print a `[warn]` naming every such
key, because it is on disk in plaintext. Prefer `"api_key_env": "MY_KEY"` (the
key then stays in the environment and never reaches any file).

Re-run seeding with `uv run "$SCRIPT" seed --project .` after adding
chapters or editing a catalogue; `--min-count N` overrides the seed
threshold for the run, and `--catalogue PATH` (repeatable) adds an
explicit catalogue file, bypassing the language filter (commit subject:
`seed: N glossary term(s)`).

**Style selection** (`--style NAME|PATH|auto`, default `classic`): a preset
name copies that guide from the skill's `assets/styles/` to
`<project>/style.md` and records `"style": NAME` in `novel_info.json` —
zero LLM calls. Presets: `classic` (measured, concise literary English for
standard xianxia/wuxia), `transmigration` (modern protagonist voice +
internet memes against a classic cultivation world), `modern`
(contemporary settings, dialogue-forward English), `literary` (elevated
epic register). A filesystem path to a .md file does the same with the file
stem as the name; a project can override/add presets by dropping .md files
into `<project>/styles/`; the `styles` subcommand lists presets (name +
description). **Choose the style deliberately after skimming a few source
chapters**: `transmigration` when the protagonist is from modern Earth
(isekai/transmigration tropes, system prompts, meme usage in the source),
`classic` for standard xianxia/wuxia, `literary` for deliberately lush
prose, `modern` for contemporary settings; when unsure after skimming,
`classic`. `--background "..."` records 2-4 sentences of novel context as
`novel_info.json:background` (fed to every prompt's
`[Background Information]` frame) — if it wasn't set at init, fill it from
the novel's synopsis/source page by editing `novel_info.json` before
translating. `style.md` is hand-editable; edits apply on the next
translate without re-init. `--style auto` is the legacy model-generated
profile path (`novel_info.json:style_profile`, one LLM call over a random
sample of source chapters; regenerate with the `profile` subcommand, whose
`--chapters N` / `--chars N` flags override the sample size) for novels
that fit no preset; `--skip-profile` is a no-op for preset styles,
and with `--style auto` it skips the profile LLM call.
`status` prints the active style line.

### 3. Translate chapters (`translate`)

```bash
uv run "$SCRIPT" translate --project . --chapters 5-20   # inclusive range; also "42" or "5-10,30"
uv run "$SCRIPT" translate --project . --next 10          # first 10 pending or in-progress chapters in order
```

Sequential by design — for operational reasons, not linguistic ones. Each
chapter's outcome is settled and committed before the next one starts, so an
interrupted batch resumes exactly where it stopped, one chapter can be retried
on its own, and the git history reads as a clean per-chapter diff. Execution
order does **not** make later chapters translate better: the significance gate
counts term occurrences across the whole source corpus
(`_gate_corpus()` joins every discovered chapter), and every chapter is
translated against the same pinned glossary either way. Already-`translated`
chapters are skipped; `--force` retranslates anyway.

Each chapter runs through a state machine (resumable; safe to Ctrl-C and
rerun the same command). A source chapter with no content lines never
enters it: `[CHAPTER_NNNN] [warn] <file>: source chapter has no content -
marked needs-review` — the chapter is marked `needs-review` outright,
with no LLM call. Per-attempt preparation happens inline before the
state machine rather than being a resumable stage: every attempt splits the
source into an indexed JSON line array and builds the *contextual glossary*
(only glossary terms actually appearing in this chapter, capped at 200,
sorted by frequency):

1. **TRANSLATE** — fill `templates/translation.md`, call the `translator`
   provider with the WHOLE chapter when its expected output fits the
   one-call budget `floor(0.8 × translate_max_output_tokens) − 256`
   (the cap defaults to 64k since v009, raised from 8k so a reasoning
   model drawing on the same budget cannot truncate the answer);
   longer chapters split by greedy per-line token-budget packing (parts
   close past that same budget, so every part takes at least one line),
   each still carrying style
   background and the previous part's tail as input context. The
   numbered-line protocol plus the corrective retry keep the
   one-line-in/one-line-out contract intact; a part whose response looks
   truncated (missing line indices / cut JSON) retries once at an escalated
   cap (`max(ceiling, min(~1.5x pack_cap, the smallest `max_tokens` across the
   translator's blocks))`, other shape
   problems at the same cap. Since v012 `translate_max_output_tokens` is a
   CEILING, not an override: each translator block's `max_tokens` is a hard
   provider limit the pipeline may lower but never raise, the sent value is
   `min(ceiling, that block's max_tokens)` per block, and chapters pack to
   `min(ceiling, smallest block)`. A block below the ceiling therefore wins and
   is supported — it draws a once-per-run note, not a warning
   (`[info] config: translation output cap is N, not
   translate_max_output_tokens (M) ...`; with a multi-block
   translator array, N is the smallest `max_tokens` across blocks — the
   minimum governs packing so no model truncates its part). Two `[warn]` lines
   still apply: a translator block below 8192 cannot be packed into, and a
   `reasoning_effort` high/xhigh/max block that the ceiling squeezes below its
   own `max_tokens` may stop converging. As of v015 a config that fans out at
   all without an authored `providers.consensus` is refused outright at load
   (exit 2) rather than warned about — with nothing authored, the arbitrator
   would be silently derived from `providers.translator[0]`, i.e. one of the
   models it is judging. A config where nothing fans out needs none. A source line whose
   estimated output exceeds
   even the escalated cap fails fast with actionable feedback
   (`TRANSLATE failed: ... source line N alone exceeds the output budget
   (estimated X tokens > Y cap); split or shorten the line manually`)
   before any model call. Validated parts are persisted as they complete
   (`chunks` in the draft state), so a crash or Ctrl-C mid-TRANSLATE
   resumes at the next part
   (`[CHAPTER_NNNN] [init] resuming translation at part k/n (m lines
   already done)`; a packing that no longer matches the saved parts —
   source or config changed — discards them with a `[warn]` and restarts
   from scratch).
2. **VALIDATE** — line count must match the source exactly; empty lines stay
   empty. Structural violations go back as feedback. The **speech
   structure** is checked here too: a mirror marks a speech on its first
   and last pieces, the pieces in between carry no quotation marks, and the
   translation has to reproduce that. The TRANSLATE prompt tells the
   translator which lines those are (`{{speech_section}}`). One check
   refuses — the source opens a speech and the translation does not open
   one, so the reader would see narration where the book has someone
   talking — and the feedback names the paragraph and both texts. The
   other three are recorded in `logs/findings.jsonl` and the chapter is
   delivered: a stray quote can be real damage (a possessive rendered as
   a quote) or a correct rendering (a title the English quotes), and the
   check cannot tell them apart. The refusal tier is calibrated against a
   real book (`scripts/calibrate_speech.py`) and a run whose refusal rate
   is out of bounds stops instead of re-translating the book — see
   `references/maintenance.md` § Speech and emphasis fidelity.
3. **BALANCE** — for every contextual glossary term: count occurrences in
   source vs translation (Levenshtein tolerance ≤ 2 on single-word targets
   of ≥ 5 letters; multi-word phrases match case-insensitively with
   hyphen/space equivalence plus an optional inflection on the final word;
   cross-entry longest-first, so a term nested inside a longer glossary
   compound — e.g. 仙界 inside 修仙界 — is credited to the longer term
   only). Fully advisory: nothing fails here. Entries in a guide-only
   category (`unit`) are skipped entirely — they are injected into the
   translation prompt as rendering guides, but their short polysemous
   source strings (里 in 这里/里面, 寸 in idioms) make counting pure noise,
   and emitting no signals also puts them beyond auto-cleanup retirement.
   Entries with no `translation` yet (minimal hand-added stubs) are skipped
   too — without a canonical rendering there is nothing to enforce.
   All three tiers (drift
   signals, under-use warnings, over-count info) surface as
   `balance_advisory` trace events; only drift signals and under-use
   warnings also print console `[warn]`s — under-use warnings capped at
   the first 5 per chapter (`[warn] ... and N more (see logs)`
   summarizes the rest), drift signals one `[warn]` each, over-count
   findings trace-log only.
   Drift signals (canonical rendering absent while the term appears ≥2× in
   the source) first run the same cleanup judgment as before (one
   `glossary`-provider call, `templates/glossary_cleanup.md`): KEEP named
   entities and named actions (people/places/sects/techniques/named
   artifacts/named realms, plus titles bound to a name — "Empress Dowager
   Zhao", "Steward Li"; "Empress Dowager" alone never qualifies) AND the
   recurring story terms of GLOSSARY_EXPAND (2026-11-14): a term whose
   drift is a VARIATION rather than noise is kept, because the entry is
   what holds the rendering steady from here — retirement is for terms
   with no fixed referent in this story. REMOVE
   class nouns (everyday words, common nouns/verbs, generic objects,
   transient phrases, standalone titles, kinship terms, and other ways one
   character addresses another — "great grandmother", "big brother").
   The retirement itself is DEFERRED: flagged terms are only dropped from
   `glossary.json` into its `retired` list after FAITH accepts the
   translation (applied alongside GLOSSARY_EXPAND; console: `[glossary]
   retired mundane term '...' (<reason>)`; trace event `glossary_cleanup`) — a
   rejected attempt retires nothing, since a bad translation is exactly
   what produces false drift. Retired terms are never re-added by `seed`
   or GLOSSARY_EXPAND. Kept signals are appended to the FAITH reviewer's
   prompt (see stage 4), which owns the verdict; cleanup errors are
   fail-safe (`[warn] glossary cleanup failed - keeping all signals: <error>`).
4. **FAITH** — the `reviewer` provider judges faithfulness line by line.
   The reviewer also receives any kept BALANCE drift signals as heuristic
   term-consistency flags: it fails on genuine terminology drift but not on
   legitimate counting false positives (nested compounds,
   inflections/hyphenations, generic words). FAILURE reasons become
   feedback (a patched rejection's are held until the patch is judged —
   see PATCH). The reviewer sees source and translation as 1-based
   `{"i", "t"}` arrays and anchors every defect: each reason starts
   `Line N:` (`Line 0:` for a chapter-wide problem) and has a matching
   `issues` entry (`line`, `severity` critical/major/minor, `category`,
   `reason`); on SUCCESS both are empty. Severity never decides the
   verdict — it only grades a FAILURE's defects. A project
   `faithfulness.md` customized before line anchors (no `"issues": [` output example in it)
   still works: FAITH then asks only for `verdict` and `reasons`, sends
   plain arrays, and never patches.
   **PATCH** — a rejection whose critical/major issues sit on a few real,
   non-empty lines (at most `patch_max_lines`, default 8, and at most
   `patch_max_fraction`, default 0.15, of the chapter's non-empty lines;
   every reason citing only lines that have an issue, a blank separator
   inside a cited range excepted; no `Line 0`; no
   `alignment` issue; no unknown severity or category; no over-bound
   glossary term confirmed — or left unruled-out by an erroring
   investigation — by the same rejection) is not retranslated whole. The
   `translator` provider re-translates just those lines from
   `templates/translation_patch.md`, seeing their context windows
   (`patch_context_window`, default 3, non-empty read-only lines on each
   side, at most 3× that many lines however many blank lines intervene)
   and the glossary, background and speech guidance for them; the
   reply is spliced into the draft and every applied patch is re-verified —
   the whole chapter goes back through VALIDATE → BALANCE → FAITH. Console:
   `[CHAPTER_NNNN] [init] PATCH (attempt N): patch k/K, lines a, b, c`,
   then `[CHAPTER_NNNN] [ok] patch k/K applied to N line(s) -
   re-verifying`. Up to `patch_max_attempts` (default 2) patches per full
   attempt; a patch that comes back malformed, mis-indexed, empty or
   unchanged, errors, or leaves a draft that fails VALIDATE, whose review
   errors, or that is rejected again and cannot be patched prints
   `[CHAPTER_NNNN] [warn] patch escalated (<reason>) - full
   retranslation` and takes the ordinary full retry, whose feedback holds
   the reasons of the latest FAITH verdict. Any rejection the selector
   cannot target safely takes that retry directly, exactly as before.
   Setting any of the three limits to 0 turns patching off; the rules are
   in `references/file-formats.md` § Draft artifacts.
5. **GLOSSARY_EXPAND** — the model proposes new terms of TWO kinds: named
   entities or named actions (personal names and their aliases, places,
   orgs, named artifacts, technique & skill names, named realms/states,
   plus titles bound to a name — "Empress Dowager Zhao" qualifies,
   "Empress Dowager" alone does not; a term must name one specific
   referent, and what one character calls another — kinship terms and
   other ways of address such as "great grandmother", "big brother",
   "my lord" — never qualifies, even for one specific person, any more
   than class nouns like 麦穗 "wheat stalks"); AND recurring story terms
   (2026-11-14, added back after the named-entity-only tightening lost
   them): an expression the story keeps using for one specific recurring
   thing whose words are ordinary vocabulary — a place the characters
   return to, a recurring object, a plot mechanism, a role the story
   keeps casting, a fixed idiom ("the side room", "the supermarket", "the
   original owner", "the little world"). Kind 2 must pass TWO extra
   tests — a translator could have chosen differently (so it can drift),
   and the story will keep using it — which is what keeps the category
   from becoming a noise channel; the novel-wide significance gate below
   is its backstop. Identical duplicates are
   skipped, conflicting
   ones are merged by the model into the existing entry. Each proposed term
   carries a one-sentence CONTEXT — how this story uses the term, who uses
   it, and what it must not be confused with — and the translation prompt
   carries it with the term; the terms pinned before the field existed get
   theirs from `glossary context --chapters SPEC`. A brand-new
   proposal must also clear a significance gate: it is counted across the
   whole source corpus and added only at >= `min_term_occurrences`
   occurrences (default 3; 0 disables the gate, and an unreadable source
   corpus fails it open), skipped below the floor with
   `[glossary] skip '<src>' - <N> occurrence(s) across the novel (min
   <M>)` — the gate also runs before nickname absorption, so an absorbed
   nickname is novel-wide significant too, and any NEW variant a
   re-proposal carries for an existing entry is gated the same way and
   dropped below the floor with `[glossary] skip variant '<v>' - <N>
   occurrence(s) across the novel (min <M>)`. Never gated: the source of
   a matched entry (matched by source or variant), already-present
   variants being restated, and real merges of a matched entry.
   Proposed categories are validated
   against the known glossary categories (the model is offered the list
   minus `unit` — units come from catalogues, not proposals): a known
   category — `unit` included — passes unchanged, an unknown one is
   coerced to `other` with `[glossary] warn unknown category '<cat>' for
   '<source>' - coerced to 'other'`, and the same coercion covers
   category updates the merge model returns for existing entries.
   Assigning `unit` to an entry that already has a translation warns
   (`[warn] glossary: '<source>' has a translation but category 'unit'
   (guide-only: balance checks skip it)`); `glossary set --category unit`
   warns the same way. Runs
   only on the
   attempt FAITH just accepted — new terms lock in after the translation is
   accepted, never from a rejected one (a chapter that ends needs-review
   adds no terms). BALANCE's deferred retirements are applied here first,
   on the same acceptance gate.
6. **CHARACTER_UPDATE** — the `characters` provider proposes additions and
   material updates to the project's `characters.json` (canonical source name,
   aliases, English name, pronouns, a ≤160-char voice note, pairwise address
   forms), merged by `source` without overwriting a concurrent manual edit.
   The characters matching the chapter ride the TRANSLATE / FAITH / PATCH
   prompts as a `[Character Voices]` block. It is **advisory**: a malformed
   response, an unreadable sheet or a provider outage only warns and the
   chapter proceeds; only a permanent provider refusal (`LLMFatal`) stops the
   run. Runs only on the accepted attempt; `characters_enabled: false` removes
   the stage, the call and the block entirely. The job inherits the GLOSSARY
   job's blocks when unauthored. Console: `[ok] characters: N updated (<sources>)`
   (only the entries the flush actually wrote), `[warn] skipped character
   update: <reason>` (an unreadable sheet at entry, or a malformed / over-cap
   row), `[warn] characters.json: <reason>` (a readable sheet with ignored
   malformed or duplicate entries), `[warn] character extraction failed -
   continuing: <Type>: <msg>`, and `[warn] characters: kept your edit to
   <source>` / `[warn] characters: kept your deletion of <source>` when a
   concurrent manual change wins; `[warn] characters.json unreadable at flush
   (...) - wrote nothing` / `[warn] characters.json changed during the flush -
   wrote nothing` / `[warn] characters.json could not be written (...) - wrote
   nothing` when the flush itself declines or fails.
7. **TN_GENERATE / TN_DEDUP** — the `annotator` provider proposes translation
   notes with line indices, glossary-aware (the prompt pins the glossary's
   deliberate renderings so transliterated or nuance-dropping renderings get
   a note for what the source term literally carries) and categorized
   (`cultural` | `idiom` | `wordplay` | `honorific` | `unit` | `other`;
   a missing/unknown category silently becomes `other`). Self-assessed
   low-confidence (`threshold: "low"`) notes are dropped by default (set
   `tn_keep_low_confidence` true to keep them); a note is kept only if the
   term wasn't annotated within the last `tn_gap_chapters` (default 10)
   chapters (`tn_history.json`). The `max_notes_per_chapter` cap is enforced
   in code after the gap rule — the prompt asks for severity-ordered entries
   (wordplay and idioms first, then references/allusions, then honorific
   nuances), so truncation keeps the most severe context loss. Whatever
   survives is then stored in reading order — ascending by the note's line
   index, which is the order the epub numbers its footnotes from. Every
   discard (low threshold, cap overflow, invalid entry) is recorded in the
   `notes/<stem>.dropped.json` review artifact (the epub builder does not
   read it), and the stage prints
   `[CHAPTER_NNNN] [ok] notes: K kept (cats); D dropped (reasons) -> notes/<stem>.dropped.json`
   (`0 kept` omits the parenthetical; a zero-drop chapter ends at the kept
   clause).
8. **ASSEMBLE** — write `translated/CHAPTER_NNNN.md` as clean markdown (no
   footnote markers, no notes section) plus the `notes/<stem>.json` sidecar
   carrying the kept notes; auto-promote. The manifest status update is
   best-effort: after retrying through Windows file-lock contention
   (exponential backoff, ~6.3s in total) it gives up with `[warn] manifest
   update failed for <file>: <reason> - chapter file is written; status
   stays in-progress` — the chapter file is complete, only the status
   stays `in-progress`. On gate failure the chapter retried
   up to `max_attempts` (default 3) with all accumulated feedback and the
   rejected translation injected into each retry; then it becomes
   `needs-review`. A FAITH rejection is patched first when it can be
   (stage 4); patches spend no attempt, their budget resets with each full
   retry, and the reasons a patch addressed are dropped from the feedback
   only once the patched draft's FAITH review returns a verdict (a new
   rejection then adds its own) — if the patched draft fails VALIDATE or
   its review errors, the original reasons stay for the full retry.

**Multi-model consensus**: every provider call the pipeline makes —
TRANSLATE, FAITH, PATCH, GLOSSARY_EXPAND, CHARACTER_UPDATE, the glossary
merge/cleanup judgments, TN_GENERATE, and the recap below — goes through the job's provider array
in `config.json` (PATCH is a `translator` call, merged through
`consensus_patch.md` instead of `consensus_translator.md` because its
candidates are line patches with no title). A single-block job makes exactly one call; a job with
two or more blocks fans the prompt out to all its models in parallel and
ONE arbitrator call merges the labeled candidates into the
final response under the task's own JSON schema, so gates and validators
see an ordinary single-model reply (console: `[consensus] {job}: {n}
model(s) - merging results via the consensus provider`). That arbitrator is
resolved PER JOB (v015): `providers.consensus_<job>` if authored, else the
global `providers.consensus` — so the translation merge and the notes merge can
use different models, and a project that authors no per-job key is unchanged.
**As of v014 a
provider failure is terminal rather than degrading**, with two lanes: a code
the provider itself calls irrecoverable (Z.AI auth / balance /
invalid-parameter) skips the retry ladder and exits **3**; a
`429`/`5xx`/connection failure that outlasts the ladder exits **4**
(resumable — chapter state is saved, and re-running the same command resumes
at the saved stage/chunk). Either way: one `[FAIL]` line, never a silent
fallback to a surviving candidate or a lone one. The ladder honors
`Retry-After` / `X-RateLimit-Reset` and is tunable through the top-level
`retry` object (`max_attempts`, `backoff_seconds`, `max_wait_seconds`,
`jitter`, `respect_retry_after`). A run that cannot reach its provider should
say so rather than emit a chapter that looks translated; the ladder is in
`references/file-formats.md` § Exit codes.
The merge is the one call allowed past its own block's `max_tokens` (an
arbitrator set to 65536 still merges full-size candidates), so a provider block
whose endpoint would reject the result should declare `max_tokens_limit` — its
hard ceiling. That key is never overridden, and it also drives the packing
budget, so chapters are never sized for a response the provider will truncate.

**Character voices**: each accepted chapter also runs one advisory
`characters`-provider call that merges into a project-owned `characters.json`
(canonical names, aliases, pronouns, a short voice note, address forms); the
characters matching the chapter ride the TRANSLATE / FAITH / PATCH prompts as a
`[Character Voices]` block. A failure there never fails a chapter, and
`characters_enabled: false` turns the whole feature off (no stage, no call, no
block, the file is never read). See `references/file-formats.md` § characters.json.

**Rolling story recap**: every chapter also maintains a running "story so
far" in `story_state.json` (one entry per chapter). After ASSEMBLE, one
`recap`-provider call (`templates/recap.md` — a job meant for a cheap
model) condenses the previous recap plus the just-finished chapter into a
≤ 120-word recap, and the next chapter's translate / faithfulness /
note-annotate prompts receive it inside their `[Background Information]`
frame, so the model translating chapter N knows the plot of chapters
1..N-1. A predecessor without an entry (chapters translated before the
feature, or a crash between assemble and record) is backfilled with one
extra call before translation starts. The recap is advisory context,
never a gate: failures only warn (`[warn] recap ...`) and the chapter
proceeds without it. Retranslating a chapter refreshes only its own entry;
later entries stay as built until those chapters are themselves
retranslated.

Gates pass → the chapter is accepted automatically. The user fixes residue by
hand if any turns up later. Each finished chapter is committed —
`translate: chapter NNNN (translated)` or
`translate: chapter NNNN (needs-review)`; `retry` commits the same way, and
skipped chapters commit nothing.

### Handling `needs-review` chapters

```bash
uv run "$SCRIPT" status --project .                # see statuses + attempt counts
uv run "$SCRIPT" status --why --project .          # + why each needs-review chapter is stuck
cat draft/CHAPTER_0007.state.json                  # full accumulated gate feedback
```

Read the feedback, then choose:
- **Fix the cause and retry**: adjust `glossary.json` (e.g., a term whose
  English translation is awkward to use verbatim — add an `alt_translations`
  entry; to propagate a changed translation to chapters already translated,
  `glossary replace` beats retranslating — see `references/maintenance.md`),
  and it is SCOPED BY THE SOURCE: it rewrites the old rendering only in the
  paragraphs whose source paragraph carries the term, so a rendering shared
  by two terms one character apart cannot rename both of them,
  or tweak `templates/`, then
  `uv run "$SCRIPT" retry --project . --chapters 7` — or
  `retry --failed` to retry every needs-review chapter at once (selection is
  by status, so hand-marked chapters are included).
- **Translate by hand**: write the final chapter to
  `translated/CHAPTER_0007.md` following the translated-chapter format
  (frontmatter + one paragraph per line; translator's notes, if any, go in
  the `notes/CHAPTER_0007.json` sidecar — see
  `references/file-formats.md`), then
  `uv run "$SCRIPT" mark --project . --chapters 7 --status translated`
  (committed as `mark: <file> -> <status>[, ...]`).

`translate --next` deliberately skips `needs-review` chapters.

### 4. Build the epub (`build-epub`)

```bash
uv run "$SCRIPT" build-epub --project .            # add --skip-check to skip validation
```

Builds `export/<title-slug>.epub` (filename from `novel_info.json`'s
`title_translated` when set — set it for an English filename; a CJK-only
title is preserved verbatim, with a console hint): flat epub3 TOC (one entry per chapter,
sorted by manifest order), metadata from `novel_info.json`, cover from
`covers/`, translation notes as real epub3 footnotes
(`epub:type="noteref"`/`"footnote"`, rendered from each chapter's
`notes/<stem>.json` sidecar, with a fallback to legacy markers baked into
the markdown), then validates with the epubcheck
docker image (when Docker/epubcheck is unavailable the check degrades
gracefully — `[warn] docker not found; epubcheck skipped` followed by
`[warn] epubcheck skipped`, and the build still succeeds with exit 0; an
epubcheck run exceeding 300s degrades the same way — `[warn] epubcheck
timed out after 300s`; so does a recognized docker infrastructure
failure — exit 125, or the common exit-1 patterns: an unreachable daemon
(including daemon-socket permission denials), a missing local image,
platform manifest mismatches, credential-helper failures, and the
registry pull refusals/rate limits — which is also reported as
`epubcheck skipped`, never as a validation failure; the pattern list is
best-effort, not exhaustive, so an unrecognized docker failure can still
be reported as a validation failure, exit 1).
The build fails loudly if epubcheck reports errors — show the
report to the user and fix the chapter(s) named in it. To run epubcheck
manually from Git Bash:

```bash
MSYS_NO_PATHCONV=1 docker run --rm -v "C:\path\to\export:/data" epubcheck /data/book.epub
```

**Auto-build**: during `translate`/`retry` the epub is rebuilt
automatically — each chapter that reaches `translated` fires a background
`build-epub` subprocess (builds run one at a time; triggers arriving
mid-build coalesce into the next build), and a final synchronous build at
batch end guarantees the finished epub includes every chapter. `export/`
thus always holds a current epub (epubcheck-validated when Docker is
available) — no manual builds
during long batches. Child build output (incl. epubcheck results) appends
to `logs/epub-build.log` with
`=== epub build after CHAPTER_NNNN.md | timestamp ===` separators; the console
prints `[epub-auto] build ok (after CHAPTER_NNNN.md)`. Failures are warnings
only and never change the translate/retry exit code (which still reflects
translation status): a stalled build is killed after 360s — the kill
takes the builder's whole process tree (taskkill /T on Windows, killpg
elsewhere), which reaches the docker CLI and its children, but the
daemon-side epubcheck container is not the builder's child and may run
to completion — docker `--rm` reaps it when it exits (`[warn] epub
auto-build stalled, killed after 360s (after <reason>) - see
logs/epub-build.log`; on a confirmed kill the dead build's pid-scoped
`export/*.epub.<pid>.tmp` sibling is swept — `[warn] removed N stale
epub temp file(s) left by the killed build`). A kill that itself fails
warns `[warn] epub auto-build: failed to kill builder (taskkill:
<error>) - it may still be running` (killpg on POSIX) and a builder
that survives the kill warns `[warn] epub auto-build builder survived
the kill - it may still be running` — neither raises, and neither
changes the exit code. A failed child prints `[warn] epub auto-build
failed, exit <code> (after <reason>) - see logs/epub-build.log`, a Ctrl-C
interrupt prints `[warn] epub auto-build interrupted`, and the
end-of-batch finalize can report `[warn] epub auto-build finalize waited
<n>s for the builder to exit`. When epubcheck is unavailable the rebuild
is skipped with `[warn] epub auto-build could not run (epubcheck
unavailable) - skipping validation` rather than surfacing as a failed
validation. Set `auto_build_epub: false` (default true) in
`config.json` to build only via the command above; Ctrl-C kills a running
background build too. Builds produce no git commits — `export/`,
`logs/`, and `covers/` are gitignored.

## Operating notes

- **The tool is fully manual-runnable** — every operation is one of the
  commands above; the agent only saves typing. `README.md` in this skill is
  the human-facing cheat sheet, and `references/cli.md` is the generated list
  of which commands exist and what flags they take.
- **Prompts follow the Hy-MT2 model card conventions**: full language names,
  `X translates to "Y"` terminology pairs, structured-data preservation
  rules for the numbered-line protocol, `[Background Information]` context
  frames (novel background + rolling story recap + previous-chunk tail +
  the contextual `[Character Voices]` block on TRANSLATE/FAITH/PATCH),
  and the cultural-
  adaptation threshold pattern for translation notes. Keep new template
  edits aligned with those patterns.
- **Providers are per job** in `config.json` (`translator`, `glossary`,
  `reviewer`, `annotator`, `recap`, `profile`, `verify`, `characters`,
  `consensus`; the `characters` job extracts the per-chapter character sheet,
  the `recap` job
  generates the rolling story-so-far recap — a cheap model is a good fit —
  the `profile` job only serves `--style auto`, and `consensus` merges
  multi-model candidates). Each block declares its wire `protocol` —
  `"openai"` (the default, absent included) speaks chat.completions against
  the OpenAI-compatible shape; `"anthropic"` speaks the native Messages API
  (bare-origin `base_url`, guided JSON via `output_config`, sampling knobs
  via `extra_body`, null-valued knobs omitted; `thinking` and
  `repetition_penalty` are openai-protocol knobs and are ignored there), so
  a mixed setup can point jobs at Claude alongside Z.AI/MiniMax/sglang).
  Each job's value is an ARRAY of provider blocks
  (a bare block object is the legacy single-model shape and loads
  unchanged); two or more blocks fan the job's prompts out to all models
  in parallel and merge via that job's arbitrator (see the multi-model
  note under the pipeline). An omitted job inherits the translator's whole
  array element-wise (authored keys win, the job's sampling defaults
  apply) — with ONE exception: `characters` inherits the GLOSSARY job's
  blocks, falling back to the translator's only when glossary is unauthored
  too, so character extraction follows that job's endpoint, model and fan-out
  width. `init --api-base` therefore authors every job except `characters`.
  `consensus` never inherits the array — exactly one block,
  defaulting to the translator's first block (its authored keys win;
  temperature 0.2 unless it sets one). As of v015 a fan-out job may also name
  its own arbitrator with an optional `consensus_<job>` sibling key
  (`consensus_translator`, `consensus_annotator`, …), which merges KEY-WISE
  onto the global block — so `{"model": "x"}` keeps the global's endpoint and
  auth — while an ABSENT key resolves to the global block unchanged. Start
  with one endpoint doing everything; later point `reviewer` at a stronger
  model, or add a second translator block, without touching the rest.
  `ping` shows what each job resolves to, one line per block: single-block
  jobs keep the bare padded job name, while a multi-block job's blocks are
  index-suffixed (`[ok] translator[0] <url> -> <model> (config model:
  <m>)`) and a repeated model inside one job warns (`[warn]
  translator[i]: same model as translator[j] (<model>) - candidates will
  be near-identical`). An in-force per-job arbitrator is probed too, labelled
  `[ok] consensus(translator) <url> -> <model>`, and deduplicated against the
  blocks already probed. Temperature and top_p
  are per-provider passthroughs (translator defaults 0.7/1.0 per the model
  card — quality across temperatures is subjective; the user tunes this).
  A per-provider `thinking` flag defaults to false (sglang
  `chat_template_kwargs.enable_thinking`) so hybrid-thinking models spend
  the output budget on the answer. That field is **sglang-only** — hosted
  APIs ignore it, so a hosted reasoning model still thinks at full depth
  and can burn the whole budget without answering. Bound it in
  `extra_body` instead (`reasoning_effort`, or `thinking: {type:
  "disabled"}` where supported); see `config.local.EXAMPLES.md`.
  Hosted providers authenticate with
  `api_key_env` (environment variable name) or `api_key` on the provider
  block.
- **Templates are per project** (`templates/`). Tuning a prompt for a
  specific novel is normal — drop your own `<name>.md` into the project's
  `templates/`, then `retry` the affected chapters. The skill's
  `assets/templates/` is the base layer and is resolved at read time, so a
  project file wins, a missing one falls through, and a shipped prompt
  improvement reaches an old project on its next run. One exception, and it is
  the useful one: a project file whose bytes are byte-identical to a revision
  the skill shipped is an **unmodified leftover**, not an override, so the
  skill's current copy is used instead. Any real edit differs by a byte, keeps
  winning, and is never overwritten. `style.md` is not an overlay — it is a
  chosen project data shape copied from `assets/styles/`.
- **Multi-model consensus arbitration is per job**: a job with two or more
  provider blocks merges its candidates through its own
  `consensus_<job>.md` (`consensus_translator.md`, `consensus_glossary.md`,
  `consensus_reviewer.md`, `consensus_annotator.md`, `consensus_recap.md`,
  `consensus_profile.md`, `consensus_characters.md`), each written for what makes a candidate better at
  *that* job — line-indexed structure and pinned terminology for a
  translation, evidence for a glossary entry, being grounded in the reviewed
  text for a finding. The general `consensus.md` is reached only for a job the
  skill ships no `consensus_<job>.md` for; it ships one for every job in
  `CONSENSUS_JOBS`, so a project's own `consensus.md` is not consulted for any
  of them, while a project's own `consensus_<job>.md` wins for its job. A
  single-block job loads no template at all.
- **Upgrading projects (`migrate`)**: `uv run "$SCRIPT" migrate --project .
  [--dry-run] [--force]` upgrades an existing project to the current
  skill version — non-destructive, re-runnable, and it never resets
  `glossary.json`/`tn_history.json`/`story_state.json` (unlike
  `init --force`). Steps live
  in `scripts/migrations/` as `v001.py`, `v002.py`, ... — one module per
  version, zero-padded so sort order = version order; the chain is
  discovered from the files present (current version = highest), so a
  skill update that needs project-side changes ships a new
  `scripts/migrations/v<NNN>.py` and nothing else. The project's
  position is the top-level integer `version` in `config.json` —
  written by `init` (fresh projects are born current) and by `migrate`
  after each successfully applied step (immediate per-step stamping, so
  a crash mid-chain resumes at the failed step; each applied step is
  committed after its stamp, subject `migrate: vNNN <DESCRIPTION>`),
  never merged from defaults; absent = 0. `migrate` runs only steps with a higher version,
  in order. v001 materializes merged config
  defaults onto disk (keys introduced after the project's init, e.g.
  `glossary_auto_cleanup`, `min_term_coverage`, plus provider-job
  normalization; user-set values always preserved) and copies shipped
  templates missing from the project's `templates/` dir without
  prompting (non-destructive; the runtime fallback would cover them
  anyway). v002 materializes the review command defaults
  (`review_batch_size`, `review_report_path`) the same add-only way
  (user-set values always preserved). v003 materializes the
  `git_commits` default the same add-only way and turns the project
  directory into a git repository (DESCRIPTION: `git history:
  materialize git_commits default, init the project repo`; the step
  itself commits nothing — the per-step commit after the stamp captures
  the fully migrated state). v004 materializes the `min_term_occurrences`
  default the same add-only way (DESCRIPTION: `add min_term_occurrences
  (novel-wide significance gate for glossary expansion)`). v005 rewords
  the shipped glossary templates so glossary terms are restricted to
  named entities, named actions, and titles bound to a name — templates
  only, no config change (DESCRIPTION: `restrict glossary terms to named
  entities, named actions, and name-bound titles`). v006 backs the
  guide-only unit category — templates only, no config change
  (DESCRIPTION: `transliterated measurement units: conversion-note
  guidance and the guide-only unit category`): `tn_generate.md` gains a
  standing exception requiring a conversion note at a transliterated
  unit's first chapter occurrence, and `glossary_review.md` exempts
  `category: "unit"` entries from the mundane judgment. v007 lands the
  rolling-recap batch (DESCRIPTION: `materialize the recap provider job;
  ship recap.md and notes_review.md; refresh tn_generate.md`): the new
  `recap` provider block is materialized into config.json (no new
  top-level key — the omitted job inherits the `translator` block), and
  the template sync ships the two new templates (`recap.md`, the rolling
  story recap prompt; `notes_review.md`, the `review notes` tier) plus
  the rewritten `tn_generate.md` — a pre-v007 project's copy always
  reads as drifted. v008 lands the provider-array batch (DESCRIPTION:
  `provider arrays + the consensus job (multi-model consensus); ship
  consensus.md`): every `providers.<job>` value is normalized to an
  array of blocks (a legacy single-block dict wraps into a one-element
  array; user-set keys kept verbatim) and the new `consensus` job is
  materialized (an omitted job still inherits the translator's list;
  consensus itself is exactly one block), with the template sync
  shipping the new `consensus.md` synthesis prompt. v009 raises the
  translation output budget (DESCRIPTION: `raise the translation output
  budget to 64k (translate_max_output_tokens 8192->65536 and provider
  max_tokens 16384->65536, together)`): both numbers move in the same step,
  since the truncation-retry cap is clamped to the smallest translator
  `max_tokens` and raising only the translate cap would make the retry
  smaller than the attempt it retries. Only values still equal to the old
  default are rewritten, so custom numbers survive. v010 renames source
  chapters to the fixed 4-digit, all-caps canonical form (DESCRIPTION: `rename
  source chapters to the fixed 4-digit, all-caps canonical form
  (Chapter_001.md -> CHAPTER_0001.md), carrying chapters.json,
  story_state.json and the per-chapter artifacts`): the old regex accepted
  1-4 digits, any case, and an optional letter suffix, so a project with
  `Chapter_001.md` or
  `Chapter_0042a.md` silently loses those chapters after the tightening — no
  manifest entry, no status, no translation target. v010 renames the source
  file **and every artifact keyed on its name** (`translated/<file>`,
  `draft/<stem>.*`, `notes/<stem>*`, `chapters.json`'s `file`,
  `story_state.json`'s recap keys); artifacts move before the manifest is
  rewritten, so a mid-way failure leaves the manifest pointing at names that
  still exist. An existing target is never clobbered. **Extra chapters — a
  letter suffix — are deliberately NOT renamed**: they produce a `[warn]`
  naming each file and telling the operator to hand the decision to their
  agent, because with the suffix gone the mechanical rename would be
  `Chapter_0042a.md` → `CHAPTER_0042.md`, clobbering a real chapter. If you see
  that warning, read the TOC, give each extra chapter its own number, rename to
  `CHAPTER_NNNN.md`, and update `chapters.json`, `story_state.json`, `draft/`,
  `translated/` and `notes/` to match. v012 is report-only (DESCRIPTION: `decouple
  translate_max_output_tokens from provider max_tokens (the key is now a ceiling
  a block can lower, not an override; report mismatched translator pairs)`): it
  rewrites nothing and only explains a mismatched pair, because a resolution
  change has no old-default sentinel to rewrite against. Where it reports one,
  a chapter already mid-translation re-packs to the tightest block and restarts —
  tell the operator before resuming a batch. v013 is report-only too
  (DESCRIPTION: `provider max_tokens_limit: a block may declare its provider's
  hard output ceiling, which binds the consensus synthesis too; report a
  consensus block the merge would exceed`): it adds no key and rewrites nothing,
  and reports the number the consensus merge would send when it exceeds that
  block's own `max_tokens` and no `max_tokens_limit` is declared. Tell the
  operator to add the key if their provider rejects that many — as of v014 that
  failure is an immediate `exit 3`, not a silent degrade to one candidate. v014
  is report-only as well (DESCRIPTION: `a provider failure that exhausts its
  retries is now fatal (exit 3) instead of degrading quietly, and Z.AI
  irrecoverable codes skip the retry ladder; report provider blocks with no
  usable credential`): it rewrites nothing and only reports a provider block
  with no usable credential, which would now stop the run at its first call.
  An unset `api_key_env` in the shell running `migrate` is a `[warn]`, not a
  refusal — the operator's real shell usually has it. v015 is report-only
  (DESCRIPTION: `a fan-out job can name its own arbitrator:
  providers.consensus_<job> overrides providers.consensus for that job's
  merge; report which arbitrator each fan-out job resolves to`): it adds an
  optional per-job arbitrator key and reports which one each fan-out job
  resolves to, rewriting nothing. v016 is the **breaking** one (DESCRIPTION:
  `v2 config layering: strip the defaults and overlay values materialized
  into config.json, and the retired default endpoint`): it hands a project
  back its authored keys. Every project written before it had `DEFAULTS` —
  and the machine overlay's endpoint, model and auth — copied into its own
  `config.json`, and v016 strips both back out, so from v016 a project's file
  holds only what a human put there. Three classes are stripped: a `base_url`
  byte-equal to the retired default private LAN address (reported as
  `[warn] ... was the retired default ...; set it in config.local.json or the
  project`), every provider key still equal to that job's shipped default,
  and every top-level key still equal to a `DEFAULTS` value — a value you
  actually chose is never touched. **A migrated project may therefore need an
  endpoint it does not have any more**: layer 0 ships none, so set one in
  `config.local.json` (or the project) or every command will refuse the load
  with `[FAIL] cannot read config.json: providers.translator resolves no
  base_url`. `migrate` itself keeps working in that state — it makes no
  provider call and is how you would refresh templates or pick up a later
  step. v017 is the template-layering counterpart (DESCRIPTION: `v2 template
  layering: delete project template files that are unmodified shipped copies;
  keep every customization`): `init` used to copy all eleven shipped templates
  into every project, so v017 deletes each project copy that is byte-identical
  to a revision the skill shipped (`assets/templates/.history.json`) and keeps
  every customization untouched — the deletion is byte identity, not a judgement
  about content, so `--force` and the interactive prompt never apply to it.
  After it, `templates/` holds only prompts you actually wrote. A template that
  exists but
  differs from the shipped one is
  prompted for interactively, one prompt per template:
  `templates ~ <name>.md differs from the shipped copy - overwrite
  it? [y/N]` — Enter/n keeps the project's version (the default; it
  may be a user customization), y overwrites it with the shipped
  copy. `--force`
  answers yes to all prompts (no prompting); non-interactive runs
  (stdin not a TTY: piped, scripted, CI) never prompt and never
  block — differing templates are kept with a `[warn]` line.
  `--dry-run` reports differing templates without prompting or
  writing. A project already current no longer just reports the
  version and exits: `migrate` runs a read-only-when-clean template
  maintenance pass (same prompt rules — missing templates copied,
  differing ones prompted / `--force`-refreshed) that leaves the
  version stamp untouched, so `migrate --force` on a current project
  refreshes stale templates instead of silently doing nothing (a pass
  that changed files commits `migrate: refresh templates`; a missing
  repository — a v003 whose `git init` failed once — is backfilled,
  committing `migrate: backfill git repository` when only the repo was
  created). The
  chain still gates structural steps; template refresh is maintenance,
  not a chain step. Later steps: v018 records the `verify` provider job
  (report-only for config; it syncs the job's two prompt templates), v019
  reworks verify stage 2's prompt (merged evidence blocks instead of one
  window per hit; templates only), and v020 reports which provider blocks
  in the project's config.json declare a wire `protocol` (`"openai"` default
  or `"anthropic"` for native-Messages endpoints — report-only, nothing
  materialized; an unknown or present-null value is a `[FAIL]`, though
  through the CLI `migrate`'s own load pre-flight refuses that config
  first), and v021 introduces the character voice sheet: it creates
  `characters.json` when missing (never touching an existing one), ships
  `character_extract.md` and `consensus_characters.md`, and DELETES a
  `providers.characters` block that only mirrors `providers.glossary` so the
  new job keeps inheriting it instead of freezing. Exit 0 ok/no-op, 2 usage
  error (missing config.json, missing skill templates dir, unreadable
  version key, broken chain, project newer than the skill).
- **Glossary and notes maintenance**: hand-fixes to `glossary.json` are
  safe any time — the balance check reads it fresh for every chapter. The
  maintenance workflows — `review glossary` (entry audit, `--fix`),
  `review notes` + `tn` (translator's-note quality and re-check),
  `recap` (regenerate rolling recaps), `glossary expand` (re-run glossary
  expansion for already-translated chapters),
  `review fix` (apply a review report), `glossary
  set|merge|retire|replace|search|count`, `util replace` — are documented
  in `references/maintenance.md`; read it before running any of them, or
  when the user asks to audit, fix, merge/dedupe, or retire glossary
  terms, propagate a changed translation, re-check notes, walk through
  `review-report.md` findings, change auto-retirement
  (`glossary_auto_cleanup`, the `retired` list), or check a term's
  significance (`glossary count`).
- **Whole-book glossary drift (`verify`)**: `uv run "$SCRIPT" verify --project
  <dir>` asks, for every chapter that has both a source and a translation,
  whether forcing a pinned glossary rendering **mistranslates** anywhere it
  appears — the contamination that spreads forward, since every later chapter is
  translated against the same entry. Two stages: a deterministic scan matches
  the chapter's source against the glossary and checks how the translation
  rendered those terms (the same balance rule the pipeline's advisory uses), and
  model calls are spent **only on the terms that scan flags**, asking whether the
  low count is a real sense the pinned rendering cannot carry. Stage 2 batches
  **by term across the book**, not by chapter, because drift is "the same word
  meaning different things in different contexts" and that is only visible by
  laying one term's usages against each other; each call carries **blocks** — a
  hit's ±2-line window (`CONTEXT_WINDOW`), overlapping or touching windows merged
  into one span — with source and translation paired at the same line numbers, and
  the blocks formed **before** batching so a line near two hits is presented once.
  A term whose evidence exceeds one call's 128,000-character payload cap is split
  across follow-up calls so none is ever dropped, and the call count is printed. It is
  advisory and **never rewrites a translated chapter**; a confirmed term marks
  its chapter `needs-review`, which is what makes it eligible for `retry`, so
  the flip happens **only** on a model confirmation and never on a counting hit.
  The same confirmation also flags the **glossary entry** as contaminated — the
  chapter flip fixes the past, a fixed entry stops the next chapter — on the
  console and in the report; `glossary.json` itself is never written, since it
  feeds the translator's pinned-terms list. The full result set is written to
  `logs/verify.jsonl` (`--out PATH` to redirect), one line per chapter examined
  including the clean ones plus one per contaminated entry, each tagged `kind`.
  Exit 0 nothing confirmed, 1 something was confirmed or a chapter could not be
  checked (an unreadable chapter, or one whose translation line count differs
  from its source's, which the pairing cannot trust). Read this when the user
  asks whether a glossary term is right for the
  book as a whole, whether a translation is faithful to a pinned term, or
  whether a term should be split, retired or given a different rendering —
  `verify` says which chapters to look at; `review glossary` is the separate
  per-entry audit, and `review fix` applies it.
- **The drift check also runs by itself** after `glossary replace | set |
  merge | retire` and after `review fix`, so a cascade is caught where it is
  created instead of waiting for someone to remember `verify`. It re-checks
  only the chapters the edited term actually occurs in — the free scope the
  balance advisory already computes — so it never pays for the whole book, and
  a term occurring in no chapter costs nothing. It is **advisory**: findings
  are printed as `[warn] verify: ...` and the originating command still exits
  0, so existing automation is not broken by a cascade being detected. Pass
  `--strict` to make a confirmed cascade exit 1 — it governs that exit code
  and nothing else — or `--no-verify` to skip the scan and the flip together
  (both are also accepted by `review fix`, and are a usage error on
  `review glossary` / `review notes`, which change nothing). A confirmed
  chapter is flipped to `needs-review`, exactly as `verify` flips it, so it
  becomes eligible for `retry`; the automatic run never writes
  `logs/verify.jsonl`, which only the whole-book `verify` command produces, and
  is logged as a `verify_cascade` trace event instead.
- **A FAITH rejection is also checked for glossary over-binding**: when the
  faithfulness gate rejects a translation, the pipeline asks whether a pinned
  term is why — a fault fixed in `glossary.json`, not by another attempt. The
  gate is free: the chapter is dismissed unless it also declined a pinned term
  the source matched — rendered below the usage floor, or not at all — so
  rejections unrelated to the glossary spend nothing. Survivors
  go through the same stage 2 and print `[warn] [CHAPTER_NNNN] glossary
  over-binding: forcing '<term>' as '<pinned>' mistranslates this chapter; fix
  the glossary entry, not the translation`. Skip it with `--no-verify` on
  `translate` / `retry`. A rejection with any confirmed over-binding is never
  patched — patching against the glossary that caused the defect is unsafe —
  so it takes the full retry; neither is one whose investigation considered
  the chapter but hit errors, since over-binding was not ruled out.
- **Reading the trace logs**: every run writes two tiers under `logs/` —
  an orchestration timeline (`logs/run-<run_id>.jsonl`: run and chapter
  lifecycle, stage transitions, gate verdicts, degradations, one `llm_call`
  summary per model call, never a body) and the model IO for each chapter
  (`logs/chapters/CHAPTER_NNNN/run-<run_id>.jsonl`), each with an
  append-only `index.jsonl` whose unclosed `open` line marks an invocation
  that died, plus a `report.md` per chapter. Run `uv run "$SCRIPT" logs` for
  the newest run's timeline, `uv run "$SCRIPT" logs <chapter>` for that
  chapter's model IO, `--list` to enumerate runs, `--json` for a clean
  stream, `--report [--io]` to regenerate a report with model bodies. A
  whole-project dashboard is written to `logs/report.html` at the end of every
  run and rebuildable with `uv run "$SCRIPT" logs --html`, alongside its data
  contract `logs/report.json`; prefer the page when the question is about the
  project as a whole — which chapters are slow, where the tokens went, what is
  unclosed, what each model actually returned — and read the page rather than the JSONL. Read
  this when the user asks why a chapter failed, what a model actually
  returned, what a gate rejected, where the token cost went, or what happened
  before a crash.
- **New source language**: drop a catalogue JSON with the right `language`
  field into the skill's `assets/catalogues/` (see file-formats.md), pass
  `--source-lang` at init. The pipeline itself is language-agnostic.
- **Cost/cadence**: a clean chapter costs exactly **6 provider calls** —
  TRANSLATE (one per part on a longer chapter), FAITH, GLOSSARY_EXPAND,
  CHARACTER_UPDATE, TN_GENERATE, and the rolling story recap (5 with
  `characters_enabled: false`); every FAITH rejection adds 2
  more — PATCH + FAITH when the rejection is patched (a PATCH prompt carries
  the flagged lines, their context windows and the glossary, background and
  speech guidance for them, so it is far smaller than a TRANSLATE prompt),
  TRANSLATE + FAITH when it takes the full retry — so a chapter that passes
  on its second review is 8 either way (a patch that escalates adds its
  PATCH call on top of the full retry). The CHARACTER_UPDATE call is one per
  accepted chapter and follows the GLOSSARY job's fan-out width, so its
  multiplier is per job, not the translator's. The numbered `{"i", "t"}` FAITH
  arrays make each FAITH prompt somewhat larger (roughly 9 tokens even for
  a blank line). The bound: per full attempt at most `patch_max_attempts`
  PATCH calls and `1 + patch_max_attempts` FAITH reviews; per chapter at
  most `(max_attempts + 1) × (1 + patch_max_attempts)` FAITH reviews, the
  `+ 1` being the one glossary fix-retry grant — 12 with the defaults (9
  without the grant), plus at most 8 PATCH calls (6). Two call kinds scale with
  the FAITH count rather than with attempts: every FAITH rejection may run
  the glossary investigation (`verify` job calls; skipped with
  `--no-verify`, and only when its free pre-filter fires), and every
  BALANCE pass — one before each FAITH review, so a patched draft re-runs
  it — may add one cleanup-judgment call when balance flags drift signals
  and `glossary_auto_cleanup` is on. A merge call is added only when
  expansion re-proposes an existing entry with a different rendering.
  Fan-out multiplies each of those by a factor: a job whose provider array
  carries N models makes N calls plus one arbitrator call per task, so an
  N-block `translator` turns a clean chapter into 5 x (N + 1) calls — a factor,
  reported as a number and not as a reason to narrow an array. One glossary
  review pass ≈ ceil(N/review_batch_size) calls for N entries (40 by
  default), one notes review pass ≈ ceil(M/review_batch_size) calls for M
  notes. `status` before long
  batches; run `ping` first if the server was restarted.
- Script output is UTF-8 (CJK terms appear in glossary/replace/search
  lines) with stable `[ok]`/`[FAIL]`/`[warn]`/`[git]` markers prefixing
  status lines — parse the markers, don't guess. Non-zero exit is not
  just the needs-review case: `references/file-formats.md` § Exit codes
  enumerates them per command (e.g. `build-epub` exits 1 when epubcheck
  fails validation but 2 when the builder crashes; `ping` exits 2 when
  providers are unreachable). Usage/setup errors — bad arguments, missing
  files, corrupt project JSON, a numeric config key set to a non-numeric
  value or null (`[FAIL] config key '<key>' must be a number (got
  <value!r>)`) — print one `[FAIL]` line and exit 2, never a raw
  traceback.
