#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["requests>=2.31", "pyyaml>=6.0", "ebooklib>=0.18", "pillow>=10.0", "openai>=1.60", "anthropic>=1.0"]
# ///
"""novel-translator: staged, resumable CJK novel translation CLI.

The command surface -- every subcommand, flag, default and requiredness -- is
generated into `references/cli.md` by `scripts/gen_cli_doc.py`, which
`tests/test_cli_doc.py` regenerates and compares, so it is never restated here
by hand. What argparse cannot express is stated below.

Exit codes: 0 ok/no-op, 1 chapter needs-review / epubcheck failed / review fix
had failures or the report was refused as stale / glossary search found nothing
/ glossary count below threshold / tn re-check failed chapters or scanned
nothing eligible / profile generation failed / verify confirmed glossary drift
or could not check a chapter / a glossary or review-fix command run with
--strict confirmed glossary drift, 2 usage or setup error / build-epub builder
crashed / ping with one or more providers unreachable / exit 3 a provider call
failed permanently and the run stopped, which is terminal rather than degrading
to a surviving candidate / exit 4 the provider stayed rate-limited or
unreachable for the whole retry ladder — resumable: chapter state is saved and
re-running the same command continues at the saved stage (references/file-
formats.md section "Provider failure is fatal"), 130 interrupted (Ctrl-C).

Glossary-changing commands (glossary replace|set|merge|retire, and review fix)
additionally run the drift scan over the chapters the edited term occurs in; it
is advisory, so those commands keep exiting 0 unless --strict was passed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None:
        try:
            # line_buffering keeps progress prints live when stdout is piped
            # (the orchestrator's run console): a block-buffered stream would
            # hold every [CHAPTER_NNNN] line until the buffer fills or the
            # process exits. Pair with the runner's PYTHONUNBUFFERED=1.
            _stream.reconfigure(encoding="utf-8", errors="replace",
                                line_buffering=True)
        except (AttributeError, OSError):
            pass

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib import errors
from lib.commands import support
from lib.commands import build, glossary as glossary_cmd, init, logs, maintenance, notes, review, run, status, verify, voice
from lib.commands.support import CliError, _fail
from lib.glossary import store as glossary
from lib.llm import consensus, errors as llm_errors


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="translate.py",
        description="Staged, resumable novel translation pipeline (CJK -> target language).",
        allow_abbrev=False,
    )
    parser.add_argument("--project", dest="project_global", default=None,
                        help="project directory (default: current directory)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    common.add_argument("--project", dest="project", default=None,
                        help="project directory (default: current directory)")

    p = sub.add_parser("init", parents=[common], allow_abbrev=False,
                       help="initialize a project from source/ chapters")
    p.add_argument("--title", required=True, help="novel title (original language)")
    p.add_argument("--author", required=True, help="author name")
    p.add_argument("--source-url", default="", help="URL of the source novel")
    p.add_argument("--source-lang", default="zh", help="source language code (default: zh)")
    p.add_argument("--target-lang", default="en", help="target language code (default: en)")
    p.add_argument("--tags", default="", help="comma-separated tag list")
    p.add_argument("--api-base", default="",
                   help="OpenAI-compatible API base URL written into the new "
                        "project (omit to resolve the endpoint through "
                        "config.local.json or the project's own config.json; "
                        "the wire protocol is chosen per provider block via "
                        "the block's protocol field, defaulting to openai)")
    p.add_argument("--cover-url", default=None, help="URL to download the cover image from")
    p.add_argument("--style", default="classic", metavar="NAME|PATH|auto",
                   help="style guide: a preset name, a path to a .md file, or 'auto' for a model-generated profile (default: classic)")
    p.add_argument("--background", default=None,
                   help="2-4 sentences of novel background for the translator's context frame")
    p.add_argument("--skip-profile", action="store_true",
                   help="deprecated no-op for preset styles; still skips the LLM call for --style auto")
    p.add_argument("--force", action="store_true", help="reinitialize even if config.json exists")
    p.set_defaults(func=init.cmd_init)

    p = sub.add_parser("ping", parents=[common], allow_abbrev=False,
                       help="check provider endpoints and resolved models")
    p.set_defaults(func=maintenance.cmd_ping)

    p = sub.add_parser("seed", parents=[common], allow_abbrev=False,
                       help="seed the glossary from asset catalogues")
    p.add_argument("--min-count", type=int, default=None, help="minimum term count in source text")
    p.add_argument("--catalogue", action="append", default=None, metavar="PATH",
                   help="explicit catalogue path (repeatable; bypasses language filter)")
    p.set_defaults(func=init.cmd_seed)

    p = sub.add_parser(
        "migrate", parents=[common], allow_abbrev=False,
        help="upgrade a project to the current skill version (walks per-version migration scripts)")
    p.add_argument("--force", action="store_true",
                   help="overwrite templates that differ from the shipped ones")
    p.add_argument("--dry-run", action="store_true",
                   help="report what would change without writing")
    p.set_defaults(func=init.cmd_migrate)

    p = sub.add_parser("profile", parents=[common], allow_abbrev=False,
                       help="regenerate the style profile for an initialized project")
    p.add_argument("--chapters", type=int, default=None, metavar="N",
                   help="chapters to sample (default: config style_sample_chapters)")
    p.add_argument("--chars", type=int, default=None, metavar="N",
                   help="approx. source characters to include (default: config style_sample_chars)")
    p.set_defaults(func=voice.cmd_profile)

    p = sub.add_parser("styles", parents=[common], allow_abbrev=False,
                       help="list available translation style presets")
    p.set_defaults(func=voice.cmd_styles)

    p = sub.add_parser("status", parents=[common], allow_abbrev=False,
                       help="show per-chapter pipeline status")
    p.add_argument("--why", action="store_true",
                   help="show recent feedback for every needs-review chapter")
    p.set_defaults(func=status.cmd_status)

    p = sub.add_parser("sync", parents=[common], allow_abbrev=False,
                       help="re-scan source/ for new or removed chapters and rebuild the manifest")
    p.set_defaults(func=init.cmd_sync)

    p = sub.add_parser("sync-config", parents=[common], allow_abbrev=False,
                       help="report how this project's config resolves across its "
                            "three layers (writes nothing)")
    p.set_defaults(func=init.cmd_sync_config)

    p = sub.add_parser("translate", parents=[common], allow_abbrev=False,
                       help="run the translation pipeline on chapters")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--chapters", metavar="SPEC",
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    g.add_argument("--next", type=int, metavar="N", help="next N untranslated chapters")
    p.add_argument("--force", action="store_true", help="retranslate even if already translated")
    p.add_argument("--no-verify", dest="no_verify", action="store_true",
                   help="skip the glossary over-binding investigation after a FAITH rejection")
    p.set_defaults(func=run.cmd_translate)

    p = sub.add_parser("retry", parents=[common], allow_abbrev=False,
                       help="wipe chapter artifacts and translate from scratch")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--chapters", metavar="SPEC",
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    g.add_argument("--failed", action="store_true",
                   help="retry every needs-review chapter (max attempts reached)")
    p.add_argument("--no-verify", dest="no_verify", action="store_true",
                   help="skip the glossary over-binding investigation after a FAITH rejection")
    p.set_defaults(func=run.cmd_retry)

    p = sub.add_parser("mark", parents=[common], allow_abbrev=False,
                       help="force a chapter status")
    p.add_argument("--chapters", metavar="SPEC", required=True, help="chapter spec")
    p.add_argument("--status", required=True, choices=list(support.MARK_STATUSES))
    p.set_defaults(func=run.cmd_mark)

    p = sub.add_parser(
        "tn", parents=[common], allow_abbrev=False,
        help="re-evaluate translator's notes on already-translated chapters (writes the notes/ sidecar)")
    p.add_argument("--chapters", metavar="SPEC", required=True,
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    p.add_argument("--dry-run", action="store_true",
                   help="run the annotator evaluation but write nothing (LLM calls still happen)")
    p.add_argument("--no-build", action="store_true",
                   help="skip the post-run auto epub rebuild")
    p.set_defaults(func=notes.cmd_tn)

    p = sub.add_parser(
        "recap", parents=[common], allow_abbrev=False,
        help="regenerate the rolling story-so-far recap for already-translated chapters")
    p.add_argument("--chapters", metavar="SPEC", required=True,
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    p.set_defaults(func=notes.cmd_recap)

    p = sub.add_parser("review", parents=[common], allow_abbrev=False,
                       help="advisory quality review (glossary: source-translation alignment audit; notes: translator's-note quality audit; fix: apply a report's machine-applicable findings)")
    p.add_argument("subject", choices=["glossary", "notes", "fix"],
                   help="what to review")
    p.add_argument("--fix", action="store_true",
                   help="(subject=glossary only) apply guarded model-suggested fixes (translation/definition/category)")
    p.add_argument("--batch-size", type=int, default=None, metavar="N",
                   help="(subject=glossary|notes) entries per model review call (default: config review_batch_size)")
    p.add_argument("--chapters", metavar="SPEC", default=None,
                   help="(subject=notes) chapter spec, e.g. 1,3-5,CHAPTER_0007.md (default: every chapter with a notes sidecar)")
    p.add_argument("--glossary", metavar="PATH", default=None,
                   help="(subject=fix) path to the review report (default: config review_report_path)")
    p.add_argument("--dry-run", action="store_true",
                   help="(subject=fix) print each command without invoking")
    p.add_argument("--exit-on-error", action="store_true",
                   help="(subject=fix) stop at the first failed command (default: continue past failures)")
    p.add_argument("--stale-ok", action="store_true", dest="stale_ok",
                   help="(subject=fix) run the report even if the glossary changed since generation")
    p.add_argument("--no-verify", dest="no_verify", action="store_true",
                   help="(subject=fix) skip the post-fix glossary drift check")
    p.add_argument("--strict", action="store_true",
                   help="(subject=fix) exit non-zero when that check confirms drift (default: advisory, exits 0)")
    p.set_defaults(func=review.cmd_review)

    p = sub.add_parser("verify", parents=[common], allow_abbrev=False,
                       help="whole-book glossary-drift scan: does a pinned rendering mistranslate where it appears? (advisory; flags chapters needs-review, never rewrites text)")
    p.add_argument("--out", metavar="PATH", default=None,
                   help="where to write the JSONL report (default: logs/verify.jsonl; a relative path resolves against the project)")
    p.set_defaults(func=verify.cmd_verify)

    p = sub.add_parser("logs", parents=[common], allow_abbrev=False,
                       help="show the trace logs: orchestration timeline (tier 1) and per-chapter model IO (tier 2)")
    p.add_argument("spec", nargs="?",
                   help="chapter spec, resolved exactly as translate/retry/mark do (7, 1-5, CHAPTER_0007.md); "
                        "omit to show the newest run")
    p.add_argument("--run", metavar="RUN_ID",
                   help="select one run by exact id or unique prefix (scans all three buckets)")
    p.add_argument("--list", action="store_true",
                   help="list the available run ids with command, start time and chapter count")
    io_group = p.add_mutually_exclusive_group()
    io_group.add_argument("--io", dest="io", action="store_true", default=None,
                          help="include prompt/response bodies (default: follow config log_prompt_bodies)")
    io_group.add_argument("--no-io", dest="io", action="store_false",
                          help="metadata only")
    p.add_argument("--json", action="store_true",
                   help="emit one JSON object per event on stdout (and nothing else)")
    p.add_argument("--last", type=int, default=1, metavar="N",
                   help="show the newest N runs (default: 1)")
    p.add_argument("--report", action="store_true",
                   help="regenerate each matched chapter's report.md from its retained runs")
    p.add_argument("--html", action="store_true",
                   help="write the project-wide HTML dashboard to logs/report.html "
                        "(always whole-project; a SPEC does not narrow it; "
                        "embeds the latest run's prompt/response bodies per chapter)")
    p.set_defaults(func=logs.cmd_logs)

    p = sub.add_parser("util", parents=[common], allow_abbrev=False,
                       help="maintenance utilities (replace: rewrite a term across translated chapters)")
    p.add_argument("action", choices=["replace"], help="utility to run")
    p.add_argument("--source", required=True, metavar="TEXT",
                   help="text to replace (smart phrase match: case-insensitive, hyphen/space, inflections)")
    p.add_argument("--target", required=True, metavar="TEXT", help="replacement text")
    p.add_argument("--dry-run", action="store_true",
                   help="report what would change without writing")
    p.set_defaults(func=maintenance.cmd_util)

    p = sub.add_parser("glossary", parents=[common], allow_abbrev=False,
                       help="glossary upkeep (replace | set | merge | retire | search | count | expand)")
    gloss_sub = p.add_subparsers(dest="action", required=True, metavar="action")

    nested = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    nested.add_argument("--project", dest="project_action", default=None,
                        help="project directory (default: current directory)")

    cascade = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    cascade.add_argument("--no-verify", dest="no_verify", action="store_true",
                         help="skip the post-edit glossary drift check and its status flip")
    cascade.add_argument("--strict", action="store_true",
                         help="exit non-zero when that check confirms drift (governs the exit code only; a confirmed chapter is flipped either way)")

    pr = gloss_sub.add_parser("replace", parents=[nested, cascade], allow_abbrev=False,
                              help="change a term's translation and rewrite chapters")
    pr.add_argument("--source", required=True, metavar="TERM",
                    help="glossary source term (matched by source or variants)")
    pr.add_argument("--translation", required=True, metavar="TEXT",
                    help="new translation")
    pr.add_argument("--keep-alt", action="store_true",
                    help="leave alt_translations untouched; only the main translation changes")
    pr.add_argument("--dry-run", action="store_true",
                    help="report what would change without writing")
    pr.add_argument("--no-build", action="store_true",
                    help="skip the auto epub build after chapter rewrites (batch callers only)")
    pr.set_defaults(func=glossary_cmd.cmd_glossary)

    ps = gloss_sub.add_parser("set", parents=[nested, cascade], allow_abbrev=False,
                              help="edit metadata fields on a single entry (atomic, idempotent)")
    ps.add_argument("--source", required=True, metavar="TERM",
                    help="glossary source term (matched by source or variants)")
    ps.add_argument("--translation", metavar="TEXT",
                    help="new translation (CJK-checked against the source like apply_fixes)")
    ps.add_argument("--definition", metavar="TEXT",
                    help="new definition (stored as-is; may quote source-language terms)")
    ps.add_argument("--context", metavar="TEXT",
                    help="new story context: how this story uses the term, who uses it, "
                         "and what it is not to be confused with (empty string clears it)")
    ps.add_argument("--category", metavar="CAT",
                    help=f"new category (one of: {', '.join(glossary.CATEGORIES)})")
    ps.add_argument("--add-variant", action="append", default=[], metavar="V",
                    help="append V to the entry's variants (repeatable)")
    ps.add_argument("--remove-variant", action="append", default=[], metavar="V",
                    help="remove V from the entry's variants (repeatable, no-op when absent)")
    ps.add_argument("--alt-translations", metavar="LIST",
                    help="comma-separated alt_translations (REPLACES the existing list)")
    ps.add_argument("--add-alt", action="append", default=[], metavar="A",
                    help="append A to the entry's alt_translations (repeatable)")
    ps.add_argument("--remove-alt", action="append", default=[], metavar="A",
                    help="remove A from alt_translations (repeatable, no-op when absent)")
    ps.set_defaults(func=glossary_cmd.cmd_glossary)

    pm = gloss_sub.add_parser("merge", parents=[nested, cascade], allow_abbrev=False,
                              help="merge --remove into --keep; retire --remove")
    pm.add_argument("--keep", required=True, metavar="TERM",
                    help="source of the entry to keep (variants/alts unioned into)")
    pm.add_argument("--remove", required=True, metavar="TERM",
                    help="source of the entry to absorb (also appended to 'retired')")
    pm.set_defaults(func=glossary_cmd.cmd_glossary)

    pt = gloss_sub.add_parser("retire", parents=[nested, cascade], allow_abbrev=False,
                              help="retire a single source from the glossary")
    pt.add_argument("--source", required=True, metavar="TERM",
                    help="glossary source term to retire (matched by source or variants)")
    pt.set_defaults(func=glossary_cmd.cmd_glossary)

    pse = gloss_sub.add_parser("search", parents=[nested], allow_abbrev=False,
                               help="find entries by source or translation (substring + fuzzy)")
    pse.add_argument("term", metavar="TERM",
                     help="text to look for in source, variants, translation and alts")
    pse.add_argument("--max-distance", type=int, default=None, metavar="N",
                     help="max Levenshtein distance for fuzzy matches (default: config fuzzy_max_distance; 0 = substring only)")
    pse.set_defaults(func=glossary_cmd.cmd_glossary)

    pc = gloss_sub.add_parser("count", parents=[nested], allow_abbrev=False,
                              help="count a term's occurrences across the source chapters (significance check)")
    pc.add_argument("term", metavar="TERM",
                    help="source-language term to count")
    pc.add_argument("--variants", metavar="LIST", default="",
                    help="comma-separated alternative spellings/nicknames counted alongside TERM")
    pc.add_argument("--chapters", metavar="SPEC", default=None,
                    help="restrict counting to these chapters (same SPEC as 'translate --chapters')")
    pc.add_argument("--min", type=int, default=None, metavar="N",
                    help="significance threshold override (default: config min_term_occurrences)")
    pc.set_defaults(func=glossary_cmd.cmd_glossary)

    pctx = gloss_sub.add_parser(
        "context", parents=[nested], allow_abbrev=False,
        help="write a story context for the glossary terms that lack one")
    pctx.add_argument("--chapters", metavar="SPEC", required=True,
                       help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    pctx.set_defaults(func=glossary_cmd.cmd_glossary_context)

    pex = gloss_sub.add_parser(
        "expand", parents=[nested], allow_abbrev=False,
        help="re-run glossary expansion for already-translated chapters (regenerates missed terms)")
    pex.add_argument("--chapters", metavar="SPEC", required=True,
                     help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    pex.set_defaults(func=glossary_cmd.cmd_glossary_expand)

    p = sub.add_parser("build-epub", parents=[common], allow_abbrev=False,
                       help="assemble translated chapters into an EPUB")
    p.add_argument("--skip-check", action="store_true", help="skip the epubcheck validation")
    p.set_defaults(func=build.cmd_build_epub)

    return parser


def resolve_project_dir(args: argparse.Namespace) -> Path:
    """Resolve --project to the project directory: nested glossary action
    level > subcommand level > before the subcommand > "." (closest to the
    action wins; the three separate dests are documented in _build_parser)."""
    return Path(
        getattr(args, "project_action", None)
        or getattr(args, "project", None)
        or args.project_global
        or "."
    ).resolve()


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    project_dir = resolve_project_dir(args)
    try:
        return int(args.func(args, project_dir))
    except CliError as exc:
        _fail(str(exc))
        return 2
    except llm_errors.LLMFatal as exc:
        _fail(f"provider refused the request and retrying cannot help: {exc}")
        return 3
    except llm_errors.LLMExhausted as exc:
        # Exit 4 is the resumable lane: the provider was rate-limited or
        # unreachable for the whole ladder, not wrong about the request. The
        # terminal line carries a stable retry_after_s=N token when the
        # provider supplied a hint; the orchestrator parses it to schedule an
        # automatic resume at the right moment (see runner.ts/autoresume.ts).
        hint = (f" (retry_after_s={int(exc.retry_after_s)})"
                if getattr(exc, "retry_after_s", None) is not None else "")
        _fail(f"provider unavailable after the retry ladder - rate-limited or "
              f"unreachable{hint}; state is saved, rerun the same command to "
              f"resume: {exc}")
        return 4
    except errors.PipelineError as exc:
        _fail(str(exc))
        return 2
    except ValueError as exc:
        _fail(str(exc))
        return 2
    except llm_errors.LLMError as exc:
        _fail(str(exc))
        return 3
    except KeyboardInterrupt:
        _fail("interrupted (chapter state is saved; re-run to resume)")
        if consensus._ACTIVE_FANS:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(130)
        return 130
    except OSError as exc:
        _fail(f"{type(exc).__name__}: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
