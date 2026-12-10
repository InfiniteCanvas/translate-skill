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
import json
import os
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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

from lib import characters, config, pipeline, project, replace, vcs
from lib.ebook import cover, epub
from lib.glossary import store as glossary, verify as verify_mod
from lib.llm import consensus, core as llm_core, errors as llm_errors, extract as llm_extract, probe as llm_probe
from lib.logs import dashboard, logger, report
from lib.notes import recheck as tn_recheck, tn
from lib.pipeline import chapter, chat, growth, schemas, templates, util
from lib.pipeline import state as state_mod
from lib.review import fix, glossary as review, notes as review_notes
from lib.story import profile as profile_mod, recap as story, styles as styles_mod

import migrations

SKILL_ROOT = SCRIPT_DIR.parent
ASSETS_DIR = SKILL_ROOT / "assets"
CATALOGUES_DIR = ASSETS_DIR / "catalogues"
TEMPLATES_SRC_DIR = ASSETS_DIR / "templates"

MARK_STATUSES = ("translated", "pending", "needs-review")


class CliError(Exception):
    """Usage or setup error -> exit code 2."""


def _fail(message: str) -> None:
    print(f"[FAIL] {message}", file=sys.stderr)


def _run_start(project_dir: Path, cfg: dict, manifest: list[dict] | None,
               command: str, **extra) -> None:
    """Open the invocation's orchestration timeline and the project bucket's
    index.jsonl.

    Emitted from the cmd_ layer, not translate.main: main is a thin
    dispatcher with no config, manifest or results in scope. `ping` is
    excluded on purpose -- its probe bypasses llm.consensus.chat, so its run_end
    could only report fabricated zeros.
    """
    logger.log_event(project_dir, {
        "event": "run_start", "command": command,
        "argv": list(sys.argv[1:]),
        "provider_jobs": {job: [b.get("model") or "" for b in blocks]
                          for job, blocks in sorted(cfg.get("providers", {}).items())
                          if isinstance(blocks, list)},
        "manifest": ({"chapters": len(manifest),
                      "pending": sum(1 for e in manifest or []
                                     if e.get("status") == "pending")}
                     if manifest is not None else None),
        **extra,
    })
    logger.index_line(project_dir, None, "open", command=command)


def _run_end(project_dir: Path, command: str, outcome: str,
             results: dict | None = None) -> None:
    """Close the invocation's timeline. `results` is run_range's per-outcome
    chapter counts, present only for translate/retry; calls and tokens come
    from the logger's counters, which accumulate before gating.

    Also refreshes the project-wide HTML dashboard. It runs AFTER
    run_range's scheduler.finalize(), so the epub state it reads is settled,
    and it is metadata-only and bounded (~8 KB of index files in, ~30 KB of
    HTML out). See logs.dashboard.refresh for why this path does not use
    project.atomic_write_text's 6.3s retry ladder."""
    stats = logger.take_run_stats(project_dir)
    logger.log_event(project_dir, {
        "event": "run_end", "command": command, "outcome": outcome,
        "chapters": ({k: len(v) for k, v in results.items() if v}
                     if results is not None else None),
        "calls": stats["calls"], "tokens": stats["tokens"],
        "elapsed_s": stats["elapsed_s"],
    })
    logger.index_line(project_dir, None, "close", outcome=outcome)
    dashboard.refresh(project_dir)


def _load_config(project_dir: Path) -> dict:
    try:
        return config.load_config(project_dir, SKILL_ROOT)
    except FileNotFoundError as exc:
        raise CliError(f"{project_dir / 'config.json'} not found - run 'init' first") from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read config.json: {exc}") from exc


def _load_manifest(project_dir: Path) -> list[dict]:
    try:
        return project.load_manifest(project_dir)
    except FileNotFoundError as exc:
        raise CliError(f"manifest not found in {project_dir} - run 'init' first") from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read manifest: {exc}") from exc


def _probe_glossary(project_dir: Path) -> None:
    """Fail fast (CliError, exit 2) when glossary.json is unreadable/corrupt,
    instead of letting every chapter in a batch crash mid-run."""
    try:
        glossary.load(project_dir)
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read {project_dir / 'glossary.json'}: {exc}") from exc


def _load_config_lenient(project_dir: Path) -> dict | None:
    """Config for the upkeep commands that must also work on a project with no
    config.json at all, and for the epub auto-build they trigger (None skips
    the build with a warning).

    ONLY an absent file is tolerated, because only an absent file is a normal
    state here: the file-only commands (`review fix`, `util replace`,
    `glossary replace|search|count`) read chapters and glossary.json and fall
    back to config.DEFAULTS for the one threshold each wants. A config that is
    PRESENT but malformed, or that resolves no provider endpoint, is a setup
    error exactly as it is for every strict command -- swallowing it would run
    the command against defaults the user never asked for while their overlay
    sits broken on disk, so it is raised as CliError ([FAIL], exit 2)."""
    try:
        return config.load_config(project_dir, SKILL_ROOT)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read config.json: {exc}") from exc


def _load_config_for_migrate(project_dir: Path) -> dict:
    """cmd_migrate's pre-flight read: strict about a missing or malformed
    config.json, silent about an unresolved endpoint.

    `migrate` is the documented repair for a project whose config no longer
    resolves one -- v016 strips the retired default endpoint, and an
    overlay-only project resolves its endpoint in a layer a migration
    deliberately does not read. No step makes a provider call, so demanding an
    endpoint here would make the repair unreachable in exactly the state it
    exists to fix. Every other refusal (no config.json, unparseable JSON, a
    malformed providers block) still stops the run before a step runs."""
    try:
        return config.load_config(project_dir, SKILL_ROOT, require_base_url=False)
    except FileNotFoundError as exc:
        raise CliError(
            f"{project_dir / 'config.json'} not found - run 'init' first") from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read config.json: {exc}") from exc


def _maybe_autobuild(project_dir: Path, cfg: dict | None, reason: str, changed: bool) -> None:
    """One synchronous epub rebuild after in-place chapter edits, honoring
    auto_build_epub -- same 'export/ always current' philosophy as the
    translate-time auto-build. Build problems warn and never fail a replace."""
    if not changed:
        return
    if cfg is None:
        print("[warn] config.json not readable - skipping auto epub build")
        return
    if not cfg.get("auto_build_epub", True):
        return
    paths = project.paths(project_dir)
    if not paths["novel_info"].is_file():
        print("[warn] auto epub build skipped - novel_info.json not found")
        return
    try:
        novel_info = json.loads(paths["novel_info"].read_text(encoding="utf-8-sig"))
        epub_path, ok, _output = epub.build(project_dir, novel_info, cfg, False)
        if ok is None:
            print("[warn] epub auto-build could not run (epubcheck unavailable) - skipping validation")
        elif ok:
            print(f"[epub-auto] build ok (after {reason}): {epub_path}")
        else:
            print(f"[warn] epub auto-build failed validation: {epub_path}")
    except Exception as exc:
        print(f"[warn] epub auto-build failed: {type(exc).__name__}: {exc}")


def _load_novel_info(project_dir: Path) -> dict:
    """Strict novel_info.json read for commands that rewrite or build from it
    (profile, build-epub): missing file or a corrupt JSON body is a setup
    error (exit 2), never a mid-command traceback. cmd_status deliberately
    stays lenient ({}) so chapter status remains visible when this file dies."""
    paths = project.paths(project_dir)
    if not paths["novel_info"].is_file():
        raise CliError(f"{paths['novel_info']} not found - run 'init' first")
    try:
        return json.loads(paths["novel_info"].read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise CliError(f"novel_info.json is corrupt: {exc}") from exc


def _print_replacement(result: dict, dry_run: bool, old: str) -> None:
    """Shared console report for util/glossary replace chapter rewrites."""
    prefix = "[dry-run] " if dry_run else ""
    for file, count in result["per_chapter"]:
        print(f"{prefix}[replace] {file}: {count} occurrence(s)")
    for file in result["missing"]:
        print(f"[warn] translated/{file} listed as translated but missing")
    for file in result.get("unpairable", []):
        print(f"[warn] {file}: source and translation have different line "
              f"counts - the paragraphs cannot be paired, so nothing was "
              f"rewritten in it")
    if result["occurrences"] == 0:
        print(f"{prefix}[warn] no occurrences of '{old}' found "
              f"({result['scanned']} chapter(s) scanned)")
    else:
        print(f"{prefix}[ok] replaced {result['occurrences']} occurrence(s) in "
              f"{result['changed']} chapter(s) ({result['scanned']} scanned)")
    paragraphs = result.get("paragraphs")
    if paragraphs:
        print(f"{prefix}[ok] {paragraphs} paragraph(s) rewritten")


def _report_ignored_chapters(project_dir: Path) -> None:
    """Warn about source/ files that look like chapters but were not discovered.

    discovery() is deliberately silent about non-matching files -- source/
    legitimately holds more than chapters -- but a name like CHAPTER_0007.zh.md
    or CHAPTER_001.md (3-digit, no longer accepted) vanishing from the manifest
    is data loss with no signal. Every such file gets a [warn] naming it and the
    reason, plus the count, so an operator sees the gap without hand-counting
    the manifest against a table of contents."""
    ignored = project.ignored_chapters(project_dir)
    for name, reason in ignored:
        print(f"[warn] source/{name}: ignored - {reason} "
              "(rename to CHAPTER_NNNN.md - 4 digits)")
    if ignored:
        print(f"[warn] {len(ignored)} source file(s) look like chapters but "
              "were not added to the manifest")


def cmd_init(args: argparse.Namespace, project_dir: Path) -> int:
    print(f"[init] initializing project: {project_dir}")
    paths = project.paths(project_dir)

    if paths["config"].exists() and not args.force:
        raise CliError(f"{paths['config']} already exists (use --force to reinitialize)")

    src_dir = paths["source"]
    if not src_dir.is_dir():
        raise CliError(f"source directory not found: {src_dir}")
    chapters = project.discover(project_dir)
    if not chapters:
        raise CliError(
            f"no source chapters found in {src_dir}: files must be named "
            "'CHAPTER_NNNN.md' (exactly 4 zero-padded digits), e.g. "
            "CHAPTER_0001.md"
        )
    print(f"[init] found {len(chapters)} source chapter(s)")

    style_name: str | None = None
    style_body: str | None = None
    if args.style != "auto":
        style_path = Path(args.style)
        if style_path.is_file():
            style_name = style_path.stem
            try:
                text = style_path.read_text(encoding="utf-8-sig")
            except (OSError, ValueError) as exc:
                raise CliError(f"cannot read style file {style_path}: {exc}") from exc
            _description, parsed_body = styles_mod.parse_style_file(text)
            if not parsed_body.strip():
                raise CliError(f"style file {style_path} has an empty body")
            style_body = parsed_body
        else:
            style_name = args.style
            try:
                style_body = styles_mod.load_style(project_dir, args.style)
            except styles_mod.StyleError as exc:
                raise CliError(str(exc)) from exc

    if not TEMPLATES_SRC_DIR.is_dir():
        raise CliError(f"skill templates not found: {TEMPLATES_SRC_DIR}")

    try:
        overlay = config.load_local_config(SKILL_ROOT)
    except ValueError as exc:
        raise CliError(
            f"cannot read {config.local_config_path(SKILL_ROOT)}: {exc}") from exc

    authored: dict[str, Any] = {
        "source_lang": args.source_lang,
        "target_lang": args.target_lang,
    }
    if args.api_base:
        authored["providers"] = {
            job: [{"base_url": args.api_base}] for job in config.PROVIDER_JOBS
            if job not in config.JOB_INHERITANCE
        }
    try:
        authored["version"] = migrations.current_version()
    except Exception as exc:
        raise CliError(f"invalid migration chain: {exc}") from exc
    try:
        cfg = config.resolve_config(authored, overlay)
    except ValueError as exc:
        raise CliError(f"init: {exc}") from exc

    for key in ("draft", "translated", "export", "covers", "templates"):
        paths[key].mkdir(parents=True, exist_ok=True)
    print("[init] created directories: draft translated export covers templates")

    if style_name is not None:
        (project_dir / "style.md").write_text(
            (style_body or "").rstrip("\n") + "\n", encoding="utf-8", newline="\n"
        )
        print(f"[init] style: {style_name} -> style.md")
        names = [name for name, _desc in styles_mod.list_styles(project_dir)]
        print(f"[init] available styles: {', '.join(names)} (or --style auto)")
    else:
        (project_dir / "style.md").unlink(missing_ok=True)

    config.save_config(project_dir, authored)
    print(f"[init] wrote {paths['config'].name}")

    if args.api_base:
        print(f"[init] providers: {args.api_base} (every job except characters, "
              "which follows glossary)")
    else:
        print("[init] providers: none authored - resolved through "
              "config.local.json")
    if overlay is not None:
        for path_key in config.inline_api_keys(overlay):
            print(f"[warn] {path_key} is an inline key - prefer api_key_env; "
                  "config.local.json is gitignored, so the overlay itself never "
                  "reaches this project's history")
        print(f"[init] [ok] config.local.json: {len(overlay)} key(s) resolve "
              "from the skill overlay (not copied into config.json)")

    novel_info: dict[str, Any] = {
        "title": args.title,
        "title_translated": None,
        "author": args.author,
        "source_url": args.source_url,
        "tags": [t.strip() for t in (args.tags or "").split(",") if t.strip()],
        "source_lang": args.source_lang,
        "target_lang": args.target_lang,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "cover": "covers/cover.jpg",
        "style": style_name if style_name is not None else "auto",
    }
    if args.background:
        novel_info["background"] = args.background
    paths["novel_info"].write_text(
        json.dumps(novel_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"[init] wrote {paths['novel_info'].name}")

    existing_state = (
        paths["glossary"].is_file()
        or paths["characters"].is_file()
        or paths["tn_history"].is_file()
        or paths["story_state"].exists()
    )
    if existing_state and not args.force:
        print(
            "[init] preserving existing glossary.json, characters.json,"
            " tn_history.json, and story_state.json (pass --force to reset)"
        )
    else:
        if existing_state:
            try:
                terms = glossary.load(project_dir).get("terms", [])
                note = f" ({len(terms)} term(s))" if isinstance(terms, list) else ""
            except (OSError, ValueError):
                note = ""
            print(
                f"[init] --force: resetting glossary.json{note}, characters.json,"
                " tn_history.json, and story_state.json"
            )
        glossary.save(project_dir, glossary.empty())
        characters.save(project_dir, characters.empty())
        paths["tn_history"].write_text("{}\n", encoding="utf-8", newline="\n")
        paths["story_state"].unlink(missing_ok=True)
        print(f"[init] initialized {paths['glossary'].name}, "
              f"{paths['characters'].name} and {paths['tn_history'].name}")

    shipped_templates = sorted(TEMPLATES_SRC_DIR.glob("*.md"))
    if not shipped_templates:
        raise CliError(f"no *.md templates found in {TEMPLATES_SRC_DIR}")
    print(f"[init] templates: {len(shipped_templates)} shipped template(s) "
          "resolve as the base layer - nothing is copied into templates/; "
          "drop a file there to override one")

    was_repo = vcs.is_repo(project_dir)
    for line in vcs.ensure_repo(project_dir):
        print(line)
    vcs.commit(project_dir, "init: reinitialize project" if was_repo else "init: scaffold project")

    repairs = project.repair_source_chapters(project_dir, chapters)
    _report_repairs(repairs)

    backfilled = project.backfill_frontmatter(chapters, args.title, args.author, args.source_url)
    if backfilled:
        print(f"[init] backfilled frontmatter on {backfilled} bare chapter(s)")

    manifest = project.sync_manifest(project_dir)
    print(f"[init] manifest: {len(manifest)} chapter(s)")
    _report_ignored_chapters(project_dir)
    _report_completeness(project_dir)

    total_added = 0
    total_skipped = 0
    catalogues_used = 0
    if CATALOGUES_DIR.is_dir():
        for cat_path in sorted(CATALOGUES_DIR.glob("*.json")):
            try:
                catalogue = glossary.load_catalogue(cat_path)
            except Exception as exc:
                print(f"[warn] catalogue {cat_path.name}: {exc}")
                continue
            if catalogue.get("language") != args.source_lang:
                continue
            added, skipped = glossary.seed(project_dir, catalogue, config.get_number(cfg, "seed_min_count"))
            total_added += added
            total_skipped += skipped
            catalogues_used += 1
            print(f"[init] {cat_path.name}: seeded {added} terms ({skipped} skipped as duplicates)")
    else:
        print(f"[warn] catalogues directory not found: {CATALOGUES_DIR}")
    print(
        f"[init] glossary seeded {total_added} terms from {catalogues_used} catalogue(s) "
        f"({total_skipped} skipped as duplicates)"
    )

    if args.style == "auto" and not args.skip_profile:
        try:
            prof = profile_mod.generate_profile(
                project_dir, cfg,
                int(cfg.get("style_sample_chapters",
                            config.DEFAULTS["style_sample_chapters"])),
                int(cfg.get("style_sample_chars",
                            config.DEFAULTS["style_sample_chars"])),
            )
            novel_info["style_profile"] = prof
            paths["novel_info"].write_text(
                json.dumps(novel_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
            )
            print(f"[init] style profile: {prof.get('style_summary', '')[:100]}")
        except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
            raise
        except Exception as exc:
            print(f"[warn] style profile generation failed: {exc}")

    try:
        cover_path = cover.ensure_cover(project_dir, novel_info, args.cover_url)
        print(f"[ok] cover ready: {cover_path}")
    except Exception as exc:
        print(f"[warn] cover setup failed: {exc}")

    vcs.commit(project_dir, "init: reseed after reinitialize" if was_repo else "init: backfill and seed")

    print("[ok] project initialized")
    print(f"     title:    {args.title}")
    print(f"     author:   {args.author}")
    print(f"     chapters: {len(manifest)} ({args.source_lang} -> {args.target_lang})")
    if novel_info.get("style") and novel_info["style"] != "auto":
        print(f"     style:    {novel_info['style']}")
    prof = novel_info.get("style_profile")
    if isinstance(prof, dict):
        print(f"     style:    auto profile ({str(prof.get('style_summary', ''))[:60]})")
    print("next step: translate --next N   (e.g. 'translate --next 3')")
    return 0


def cmd_sync(args: argparse.Namespace, project_dir: Path) -> int:
    """Re-scan source/ and rebuild the manifest after new chapters land.

    Also the ingestion pass: it repairs the source chapters that carry a
    site's heading or a duplicated opening (never a chapter that already
    has a translation - that one is reported), and it writes what the
    book is missing to logs/completeness.json.
    """
    paths = project.paths(project_dir)
    if not paths["manifest"].is_file():
        raise CliError(f"manifest not found in {project_dir} - run 'init' first")
    prev = _load_manifest(project_dir)
    info = project.load_novel_info(project_dir)
    try:
        chapters = project.discover(project_dir)
        repairs = project.repair_source_chapters(project_dir, chapters)
        backfilled = project.backfill_frontmatter(
            chapters,
            str(info.get("title") or ""),
            str(info.get("author") or ""),
            str(info.get("source_url") or ""),
        )
        manifest = project.sync_manifest(project_dir)
    except ValueError as exc:
        raise CliError(f"cannot sync - {exc}") from exc
    if backfilled:
        print(f"[sync] backfilled frontmatter on {backfilled} chapter(s)")

    _report_repairs(repairs)
    _report_completeness(project_dir)

    _report_ignored_chapters(project_dir)

    prev_files = {e.get("file") for e in prev if e.get("file")}
    new_files = {e.get("file") for e in manifest if e.get("file")}
    added = sorted(new_files - prev_files)
    removed = sorted(prev_files - new_files)
    if added:
        print(f"[sync] added {len(added)} chapter(s): {', '.join(added)}")
    if removed:
        print(f"[sync] removed {len(removed)} chapter(s): {', '.join(removed)}")
    print(f"[ok] manifest: {len(manifest)} chapter(s)")
    vcs.commit(project_dir, "sync: rescan source")
    return 0


def _report_repairs(repairs: list[dict]) -> None:
    """What the ingestion pass changed, and what it left alone."""
    for record in repairs:
        for note in record["notes"]:
            if record["translated"]:
                print(f"[warn] {record['file']}: {note} - the chapter has a "
                      f"translation, so the source was left alone; re-translate "
                      f"it to pick the change up")
            else:
                print(f"[ok] {record['file']}: {note}")


def _report_completeness(project_dir: Path) -> None:
    """What the book is missing, and which chapters look cut short.

    The config is read leniently: a project with no config.json (or a
    broken one) still gets its completeness report, with the code
    defaults for the thresholds.
    """
    try:
        cfg = config.load_config(project_dir, SKILL_ROOT, require_base_url=False)
    except (CliError, ValueError, OSError):
        cfg = {}
    report = project.completeness_report(project_dir, cfg)
    project.write_completeness_report(project_dir, report)
    expected = report.get("expected")
    if expected:
        print(f"[ok] completeness: {report['present']} of {expected} chapter(s) "
              f"present (median {report['median_paragraphs']} paragraphs)")
    if report["missing_from_toc"]:
        print(f"[warn] completeness: {len(report['missing_from_toc'])} position(s) "
              f"the source's table of contents does not list: "
              f"{', '.join(str(n) for n in report['missing_from_toc'][:20])}"
              + (" ..." if len(report["missing_from_toc"]) > 20 else ""))
    if report["missing_from_project"]:
        print(f"[warn] completeness: {len(report['missing_from_project'])} position(s) "
              f"the source lists but the project does not hold: "
              f"{', '.join(str(n) for n in report['missing_from_project'][:20])}"
              + (" ..." if len(report["missing_from_project"]) > 20 else ""))
    for outlier in report["outliers"]:
        print(f"[warn] completeness: {outlier['chapter']} holds "
              f"{outlier['paragraphs']} paragraph(s) against the book's median "
              f"of {outlier['median']} - it looks cut short")


def cmd_sync_config(args: argparse.Namespace, project_dir: Path) -> int:
    """Report what this project's config resolves to across its three layers.

    The overlay is no longer copied here: config.local.json is a layer that
    load_config composes at read time (code defaults <- config.local.json <-
    config.json), so this command writes nothing. Copying it would freeze a
    snapshot into config.json and a later edit to the overlay would silently
    lose to that stale project value -- the opposite of what the layer is for.
    What it prints instead is the resolution: the overlay's keys, and each
    provider job's endpoint and model as the three layers settle them.

    Exit 0 on success or no-op, 2 when the overlay is missing/unreadable/
    malformed, or when the layers do not resolve a usable config (a silent skip
    would point the next translate at a different model, which is worse than a
    loud failure)."""
    try:
        overlay = config.load_local_config(SKILL_ROOT)
    except ValueError as exc:
        raise CliError(f"cannot sync config: {exc}") from exc
    if overlay is None:
        path = config.local_config_path(SKILL_ROOT)
        print(f"[ok] no local config at {path} - nothing to sync")
        return 0
    if not (project_dir / "config.json").is_file():
        raise CliError(
            f"{project_dir / 'config.json'} not found - run 'init' first")

    for path_key in config.inline_api_keys(overlay):
        print(f"[warn] {path_key} is an inline key - prefer api_key_env; "
              "config.local.json is gitignored, so it never reaches this "
              "project's history")

    cfg = _load_config(project_dir)
    keys = sorted(overlay)
    print(f"[ok] config.local.json: {len(keys)} key(s) resolve from the overlay "
          f"(config.json is not modified)")
    for key in keys:
        if key == "providers":
            continue
        print(f"[ok] {key} = {overlay[key]} (config.local.json)")
    for job in config.PROVIDER_JOBS:
        block = config.provider(cfg, job)
        print(f"[ok] {job:<10} {block.get('base_url') or '(none)'} "
              f"model={block.get('model') or '(unset)'}")
    print("[ok] layers: code defaults <- config.local.json <- config.json")
    return 0


def _ping_err(exc: Exception) -> str:
    """Compact per-job error line for ping output."""
    return f"{type(exc).__name__}: {str(exc)[:120]}"


def _ping_key(block: dict) -> tuple:
    """Identity of a provider block for ping's already-probed set: two blocks
    agreeing on all four fields are the same endpoint, model and credential,
    so probing the second would prove nothing the first did not."""
    return (str(block.get("base_url", "")), str(block.get("model") or ""),
            str(block.get("api_key_env") or ""), str(block.get("api_key") or ""))


def _ping_one(label: str, pcfg: dict) -> tuple[bool, str | None]:
    """Probe one block and print its line. Returns (ok, resolved model).

    Shared by the per-job loop and the per-job-arbitrator pass so both report
    identically and -- more importantly -- fail identically, onto the same
    exit-2 path. A hosted provider may not serve /models (or auth-gate it); a
    minimal chat completion still proves routing + auth work.
    """
    base_url = str(pcfg.get("base_url", ""))
    try:
        resolved = llm_probe.resolve_model(
            base_url, headers=llm_core.auth_headers(pcfg),
            protocol=pcfg.get("protocol", "openai"))
        extra = f" (config model: {pcfg['model']})" if pcfg.get("model") else ""
        print(f"[ok] {label} {base_url} -> {resolved}{extra}")
        return True, str(pcfg["model"]) if pcfg.get("model") else resolved
    except Exception as exc:
        if not pcfg.get("model"):
            print(f"[FAIL] {label} {base_url} -> {_ping_err(exc)}")
            return False, None
        try:
            llm_probe.probe(pcfg)
            print(
                f"[ok] {label} {base_url} -> {pcfg['model']} "
                f"(chat ok; /models failed: {_ping_err(exc)})"
            )
            return True, str(pcfg["model"])
        except Exception as exc2:
            print(
                f"[FAIL] {label} {base_url} -> "
                f"/models: {_ping_err(exc)}; chat: {_ping_err(exc2)}"
            )
            return False, None


def cmd_ping(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = _load_config(project_dir)
    failed = False
    probed: set[tuple] = set()
    for job in config.PROVIDER_JOBS:
        blocks = config.provider_list(cfg, job)
        multi = len(blocks) > 1
        seen: dict[str, int] = {}
        for i, pcfg in enumerate(blocks):
            probed.add(_ping_key(pcfg))
            label = f"{job}[{i}]" if multi else f"{job:<10}"
            ok, model = _ping_one(label, pcfg)
            if not ok:
                failed = True
                continue
            if multi and model in seen:
                print(f"[warn] {job}[{i}]: same model as {job}[{seen[model]}] "
                      f"({model}) - candidates will be near-identical")
            else:
                seen.setdefault(model, i)
    for job in config.PROVIDER_JOBS:
        if job == "consensus" or len(config.provider_list(cfg, job)) < 2:
            continue
        cblock = config.consensus_provider(cfg, job)
        key = _ping_key(cblock)
        if key in probed:
            continue
        probed.add(key)
        ok, _model = _ping_one(f"consensus({job})", cblock)
        if not ok:
            failed = True
    if failed:
        _fail("ping: one or more providers unreachable")
        return 2
    print("[ok] all providers reachable")
    return 0


def cmd_seed(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = _load_config(project_dir)
    if args.min_count is not None:
        min_count = int(args.min_count)
    else:
        min_count = config.get_number(cfg, "seed_min_count")

    explicit = bool(args.catalogue)
    if explicit:
        cat_paths: list[Path] = []
        for raw in args.catalogue:
            path = Path(raw)
            if not path.is_file():
                raise CliError(f"catalogue not found: {path}")
            cat_paths.append(path)
    else:
        if not CATALOGUES_DIR.is_dir():
            raise CliError(f"catalogues directory not found: {CATALOGUES_DIR}")
        cat_paths = sorted(CATALOGUES_DIR.glob("*.json"))

    lang = cfg.get("source_lang")
    total_added = 0
    total_skipped = 0
    used = 0
    for cat_path in cat_paths:
        try:
            catalogue = glossary.load_catalogue(cat_path)
        except Exception as exc:
            if explicit:
                raise CliError(f"cannot load catalogue {cat_path}: {exc}") from exc
            print(f"[warn] catalogue {cat_path.name}: {exc}")
            continue
        if not explicit and catalogue.get("language") != lang:
            continue
        added, skipped = glossary.seed(project_dir, catalogue, min_count)
        total_added += added
        total_skipped += skipped
        used += 1
        print(f"[ok] {cat_path.name}: seeded {added} terms ({skipped} skipped as duplicates)")

    if used == 0:
        print(f"[warn] no catalogues matched (language={lang})")
        return 0
    print(f"[ok] seeded {total_added} terms ({total_skipped} skipped as duplicates) from {used} catalogue(s)")
    if total_added:
        vcs.commit(project_dir, f"seed: {total_added} glossary term(s)")
    return 0


def _confirm_template_refresh(question: str) -> bool:
    """Interactive y/N prompt for overwriting a user-customized template.
    The caller (cmd_migrate) has already established that stdin is a TTY.
    y/yes refreshes; n/no or a bare Enter keeps the user's version (default
    No); unknown input re-asks. EOF counts as No; KeyboardInterrupt
    propagates (main() maps it to exit 130)."""
    while True:
        try:
            answer = input(f"{question} [y/N] ").strip().lower()
        except EOFError:
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no", ""):
            return False
        print("please answer y or n")


def cmd_migrate(args: argparse.Namespace, project_dir: Path) -> int:
    """Upgrade a project to the current skill version by walking the
    per-version scripts in migrations/ (v001, v002, ...).

    The project's version comes from the RAW config.json "version" key --
    never from the load_config merge, which deep-merges DEFAULTS and so
    could not distinguish a stamped project from a defaulted one ("version"
    deliberately never enters config.DEFAULTS for exactly that reason).
    An already-current project still gets the interactive template
    maintenance pass (missing copies, differing prompts); the version
    stamp never moves. The pre-flight read tolerates a config that resolves
    no endpoint (_load_config_for_migrate): a migration makes no provider
    call, and refusing here would block the repair of the very state that
    leaves a project without one."""
    _load_config_for_migrate(project_dir)
    if not TEMPLATES_SRC_DIR.is_dir():
        raise CliError(f"skill templates not found: {TEMPLATES_SRC_DIR}")

    confirm = _confirm_template_refresh if sys.stdin.isatty() else None

    try:
        raw = json.loads((project_dir / "config.json").read_text(encoding="utf-8-sig"))
        src_version = int(raw.get("version", 0))
    except (OSError, TypeError, ValueError) as exc:
        raise CliError(
            f"cannot read version from {project_dir / 'config.json'}: {exc}"
        ) from exc

    try:
        steps = migrations.chain()
        cur = migrations.current_version()
    except Exception as exc:
        raise CliError(f"invalid migration chain: {exc}") from exc

    if src_version > cur:
        raise CliError(
            f"project config version {src_version} is newer than this skill's "
            f"chain ({cur}) - update the skill"
        )

    pending = [step for step in steps if step.VERSION > src_version]
    if not pending:
        print(f"[ok] project already at version {cur}")
        created = False
        if not args.dry_run and vcs.available() and not vcs.is_repo(project_dir):
            for line in vcs.ensure_repo(project_dir):
                print(line)
            created = True
        maintenance = migrations.common.sync_templates(
                project_dir, TEMPLATES_SRC_DIR, args.dry_run, args.force, confirm)
        for line in maintenance:
            print(("[dry-run] " + line) if args.dry_run else line)
        if not args.dry_run and (created or maintenance):
            vcs.commit(
                project_dir,
                "migrate: refresh templates" if maintenance
                else "migrate: backfill git repository",
            )
        return 0

    for step in pending:
        verb = "would apply" if args.dry_run else "applying"
        print(f"[migrate] {verb} v{step.VERSION:03d}: {step.DESCRIPTION}")
        for line in step.migrate(project_dir, TEMPLATES_SRC_DIR,
                                 args.dry_run, args.force, confirm):
            print(("[dry-run] " + line) if args.dry_run else line)
        if not args.dry_run:
            stamped = json.loads((project_dir / "config.json").read_text(encoding="utf-8-sig"))
            stamped["version"] = step.VERSION
            config.save_config(project_dir, stamped)
            vcs.commit(project_dir, f"migrate: v{step.VERSION:03d} {step.DESCRIPTION}")

    verb = "would migrate" if args.dry_run else "migrated"
    print(f"[ok] {verb} project: version {src_version} -> {pending[-1].VERSION}")
    print("next step: 'seed' for new catalogue terms; 'review glossary' to re-audit the glossary")
    return 0


def cmd_profile(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = _load_config(project_dir)
    paths = project.paths(project_dir)
    novel_info = _load_novel_info(project_dir)

    sample_chapters = (
        int(args.chapters) if args.chapters is not None
        else config.get_number(cfg, "style_sample_chapters")
    )
    sample_chars = (
        int(args.chars) if args.chars is not None
        else config.get_number(cfg, "style_sample_chars")
    )

    try:
        _run_start(project_dir, cfg, None, "profile",
                   chapters=sample_chapters, chars=sample_chars)
        prof = profile_mod.generate_profile(project_dir, cfg, sample_chapters, sample_chars)
    except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
        _run_end(project_dir, "profile", "failed")
        raise
    except Exception as exc:
        _fail(f"style profile generation failed: {type(exc).__name__}: {exc}")
        _run_end(project_dir, "profile", "failed")
        return 1

    novel_info["style_profile"] = prof
    paths["novel_info"].write_text(
        json.dumps(novel_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print("[ok] style profile written to novel_info.json")
    vcs.commit(project_dir, "profile: regenerate style profile")
    if (project_dir / "style.md").is_file():
        print("[warn] style.md exists and takes precedence over the profile - delete it to activate the profile")
    print(f"style_summary: {prof.get('style_summary', '')}")
    _run_end(project_dir, "profile", "completed")
    print(f"background: {prof.get('background', '')}")
    return 0


def cmd_styles(args: argparse.Namespace, project_dir: Path) -> int:
    rows = styles_mod.list_styles(project_dir)
    if not rows:
        print("(no style presets found)")
        return 0
    width = max(len(name) for name, _ in rows)
    for name, desc in rows:
        print(f"{name:<{width}}  {desc}")
    print("\nuse: init --style NAME   (or --style auto for a model-generated profile)")
    return 0


def cmd_status(args: argparse.Namespace, project_dir: Path) -> int:
    manifest = _load_manifest(project_dir)
    paths = project.paths(project_dir)
    discovered = {c.file for c in project.discover(project_dir)}
    manifest_files = {e.get("file") for e in manifest if e.get("file")}
    untracked = sorted(discovered - manifest_files)
    missing = sorted(manifest_files - discovered)
    if untracked:
        print(f"[warn] {len(untracked)} source file(s) not in manifest - run 'sync'")
    if missing:
        print(f"[warn] {len(missing)} manifest entry(ies) missing from source/ - run 'sync'")
    entries = sorted(manifest, key=lambda e: int(e.get("order", 0)))

    rows: list[tuple[str, str, str, str, str]] = []
    for entry in entries:
        state = state_mod.load_state(paths["draft"], entry["file"])
        attempts = "-" if state is None else str(state.get("attempt", 0))
        rows.append(
            (
                str(entry.get("order", "")),
                entry["file"],
                str(entry.get("status", "?")),
                attempts,
                str(entry.get("title") or ""),
            )
        )

    ow = max([len(r[0]) for r in rows] + [len("ORDER")])
    fw = max([len(r[1]) for r in rows] + [len("FILE")])
    sw = max([len(r[2]) for r in rows] + [len("STATUS")])
    aw = max([len(r[3]) for r in rows] + [len("ATT")])
    print(f"{'ORDER':>{ow}}  {'FILE':<{fw}}  {'STATUS':<{sw}}  {'ATT':>{aw}}  TITLE")
    for r in rows:
        print(f"{r[0]:>{ow}}  {r[1]:<{fw}}  {r[2]:<{sw}}  {r[3]:>{aw}}  {r[4]}")

    print()
    for status in project.STATUSES:
        count = sum(1 for e in manifest if e.get("status") == status)
        print(f"{status:>13}: {count}")
    try:
        g = glossary.load(project_dir)
        print(f"{'glossary':>13}: {len(g.get('terms', []))} terms")
    except (OSError, ValueError) as exc:
        print(f"{'glossary':>13}: [warn] unreadable ({exc})")
    history = tn.load_history(project_dir)
    print(f"{'tn_history':>13}: {len(history)} terms")

    if paths["novel_info"].is_file():
        novel_info = project.load_novel_info(project_dir)
        _style_summary, style_tier = styles_mod.resolve_style(project_dir, novel_info)
        if style_tier == "style_md":
            name = novel_info["style"] if isinstance(novel_info.get("style"), str) else "custom"
            print(f"{'style':>13}: {name} (style.md)")
        elif style_tier == "profile":
            print(f"{'style':>13}: auto profile")
        else:
            print(f"{'style':>13}: default fallback")

    if args.why:
        for entry in entries:
            if entry.get("status") != "needs-review":
                continue
            file = entry["file"]
            state = state_mod.load_state(paths["draft"], file)
            if state is None:
                print(f"\n{file} (attempt -):\n    (no state file)")
                continue
            print(f"\n{file} (attempt {state.get('attempt', 0)}):")
            feedback = state.get("feedback")
            recent = [
                fb for fb in (feedback if isinstance(feedback, list) else [])
                if isinstance(fb, str)
            ][-3:]
            if recent:
                for fb in recent:
                    print(f"    {fb[:200]}")
            else:
                print("    (no feedback)")
    return 0


def cmd_translate(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = _load_config(project_dir)
    manifest = _load_manifest(project_dir)
    _probe_glossary(project_dir)
    force = bool(args.force)
    _run_start(project_dir, cfg, manifest, "translate", force=force)

    if args.next is not None:
        if args.next < 1:
            raise CliError("--next must be a positive integer")
        ordered = sorted(manifest, key=lambda e: int(e.get("order", 0)))
        if force:
            pool = [e["file"] for e in ordered]
        else:
            pool = [e["file"] for e in ordered if e.get("status") in ("pending", "in-progress")]
        files = pool[: args.next]
        if not files:
            print("[ok] nothing to translate (no pending or in-progress chapters; needs-review chapters require 'retry')")
            return 0
    else:
        files = util.parse_range(args.chapters, manifest)

    print(f"[init] translating {len(files)} chapter(s)" + (" (force)" if force else ""))
    results = chapter.run_range(project_dir, files, cfg, force=force,
                                verify_on_faith=not bool(getattr(args, "no_verify", False)))
    _run_end(project_dir, "translate", "completed", results)

    print()
    print(
        f"[ok] translated: {len(results['translated'])}  "
        f"needs-review: {len(results['needs-review'])}  "
        f"skipped: {len(results['skipped'])}"
    )
    if results["needs-review"]:
        _fail("chapters need review: " + ", ".join(results["needs-review"]))
        return 1
    return 0


def cmd_retry(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = _load_config(project_dir)
    manifest = _load_manifest(project_dir)
    _probe_glossary(project_dir)
    _run_start(project_dir, cfg, manifest, "retry", failed=bool(args.failed))
    if args.failed:
        files = [
            e["file"]
            for e in sorted(manifest, key=lambda e: int(e.get("order", 0)))
            if e.get("status") == "needs-review"
        ]
        if not files:
            print("[ok] no needs-review chapters to retry")
            return 0
    else:
        files = util.parse_range(args.chapters, manifest)
    paths = project.paths(project_dir)

    def clear_one(file: str) -> None:
        """Clear ONE chapter's artifacts immediately before it runs.

        Deliberately not a batch loop before run_range: an abort (Ctrl-C, or
        an LLMExhausted provider outage) must not erase the artifacts of
        chapters the batch never reached. run_chapter reloads the manifest
        after this callback, so the pending status is what it sees."""
        stem = Path(file).stem
        for artifact in (f"{stem}.state.json", f"{stem}.md", f"{stem}.lines.json"):
            (paths["draft"] / artifact).unlink(missing_ok=True)
        (paths["translated"] / file).unlink(missing_ok=True)
        (tn.notes_path(project_dir, file)).unlink(missing_ok=True)
        (tn.dropped_path(project_dir, file)).unlink(missing_ok=True)
        manifest_now = project.load_manifest(project_dir)
        project.set_status(manifest_now, file, "pending")
        project.save_manifest(project_dir, manifest_now)
        print(f"[init] {file}: cleared artifacts, status pending")

    results = chapter.run_range(project_dir, files, cfg, force=False,
                                verify_on_faith=not bool(getattr(args, "no_verify", False)),
                                prepare=clear_one)
    _run_end(project_dir, "retry", "completed", results)

    print()
    print(
        f"[ok] translated: {len(results['translated'])}  "
        f"needs-review: {len(results['needs-review'])}  "
        f"skipped: {len(results['skipped'])}"
    )
    if results["needs-review"]:
        _fail("chapters need review: " + ", ".join(results["needs-review"]))
        return 1
    return 0


def cmd_mark(args: argparse.Namespace, project_dir: Path) -> int:
    manifest = _load_manifest(project_dir)
    files = util.parse_range(args.chapters, manifest)
    paths = project.paths(project_dir)

    if args.status == "translated":
        missing = [f for f in files if not (paths["translated"] / f).is_file()]
        if missing:
            raise CliError(
                "cannot mark translated, missing output file(s): "
                + ", ".join(f"translated/{f}" for f in missing)
            )

    for file in files:
        project.set_status(manifest, file, args.status)
        print(f"[ok] {file} -> {args.status}")
    project.save_manifest(project_dir, manifest)
    vcs.commit(project_dir, "mark: " + ", ".join(f"{f} -> {args.status}" for f in files))
    return 0


def cmd_tn(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = _load_config(project_dir)
    manifest = _load_manifest(project_dir)
    files = util.parse_range(args.chapters, manifest)
    _run_start(project_dir, cfg, manifest, "tn",
               dry_run=bool(args.dry_run), chapters=len(files))
    result = tn_recheck.recheck_chapters(
        project_dir, manifest, files, cfg, dry_run=bool(args.dry_run)
    )
    logger.log_event(project_dir, {"event": "tn_recheck", **result})
    _run_end(project_dir, "tn", "completed")
    prefix = "[dry-run] " if args.dry_run else ""
    print(
        f"{prefix}[ok] tn re-check: {result['scanned']} chapter(s) scanned, "
        f"{result['changed']} changed, "
        f"{result['notes_before']} -> {result['notes_after']} note(s)"
    )
    if not args.dry_run and not args.no_build:
        _maybe_autobuild(project_dir, cfg, "tn", result["changed"] > 0)
    if result["failed"]:
        _fail(f"tn re-check: could not re-evaluate: {', '.join(result['failed'])}")
        return 1
    if result["scanned"] == 0:
        _fail("tn re-check: no eligible translated chapters in range")
        return 1
    return 0


def cmd_recap(args: argparse.Namespace, project_dir: Path) -> int:
    """Regenerate rolling recaps for already-translated chapters.

    The pipeline treats recap generation as advisory (a missing recap only
    loses cross-chapter context), so a provider hiccup during ASSEMBLE leaves
    the chapter translated with a gap in story_state.json. This command is the
    deliberate repair path: it rebuilds the selected entries from translated/
    and reports per-chapter failures instead of swallowing them.
    """
    cfg = _load_config(project_dir)
    manifest = _load_manifest(project_dir)
    files = util.parse_range(args.chapters, manifest)
    _run_start(project_dir, cfg, manifest, "recap", chapters=len(files))
    paths = project.paths(project_dir)
    done: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    for file in files:
        if not (paths["translated"] / file).is_file():
            print(f"[recap] {file}: [warn] skipped - not translated yet")
            skipped.append(file)
            continue
        try:
            recap = story.regenerate_recap(project_dir, cfg, manifest, file)
        except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
            _run_end(project_dir, "recap", "failed")
            raise
        except Exception as exc:
            print(f"[recap] {file}: [warn] failed: {type(exc).__name__}: {exc}")
            failed.append(file)
            continue
        print(f"[recap] {file}: regenerated ({len(recap.split())} words)")
        done.append(file)
    _run_end(project_dir, "recap", "completed",
             {"regenerated": done, "skipped": skipped, "failed": failed})
    print(f"[ok] recap: {len(done)} regenerated, {len(skipped)} skipped, "
          f"{len(failed)} failed")
    if failed:
        _fail("recap: failed for " + ", ".join(failed))
        return 1
    if not done:
        _fail("recap: no eligible translated chapters in range")
        return 1
    return 0


def cmd_verify(args: argparse.Namespace, project_dir: Path) -> int:
    """Whole-book glossary-drift scan: two stages, one JSONL, advisory only.

    Stage 1 is deterministic and free (lib/glossary/verify.py: source matched against
    the glossary, then the translation's rendering checked); stage 2 spends the
    `verify` provider job's calls on the terms that scan flags, and asks whether
    forcing the pinned rendering produces a mistranslation. Stage 2 batches BY
    TERM across the book, because "different words in different contexts" is
    only visible by comparing one term's usages against each other, and splits a
    term's occurrences into follow-up calls so no context is ever dropped. The
    verdict is still per (term, chapter).

    The status flip is the one write that touches project state, and it fires
    ONLY on a stage-2 confirmation: `needs-review` is what makes a chapter
    eligible for `retry`, so a counting heuristic must never schedule a
    re-translation. Nothing in translated/ is ever rewritten, and glossary.json
    is never written either -- a confirmation is additionally reported as a
    per-term contamination record instead.

    --out defaults to logs/verify.jsonl; a relative --out resolves against the
    project directory, so the artifact lands beside the chapters it describes
    wherever the command was run from. Every line carries a `kind`: "chapter"
    for the per-chapter record, "contamination" for a confirmed glossary entry."""
    cfg = _load_config(project_dir)
    manifest = _load_manifest(project_dir)
    out_path = Path(args.out) if args.out else Path("logs/verify.jsonl")
    if not out_path.is_absolute():
        out_path = project_dir / out_path
    _run_start(project_dir, cfg, manifest, "verify", out=str(out_path))
    try:
        result = verify_mod.verify_project(project_dir, cfg)
    except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
        _run_end(project_dir, "verify", "failed")
        raise

    _flip_confirmed(project_dir, manifest, result["confirmed_chapters"])
    if result["confirmed_chapters"]:
        project.save_manifest(project_dir, manifest)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        "".join(json.dumps({"kind": "chapter", **record}, ensure_ascii=False)
                + "\n" for record in result["chapters"])
        + "".join(json.dumps({"kind": "contamination", **term},
                             ensure_ascii=False) + "\n"
                  for term in result["contaminated_terms"]),
        encoding="utf-8", newline="\n")

    logger.log_event(project_dir, {
        "event": "verify",
        "chapters": result["examined"],
        "flagged": result["flagged"],
        "confirmed": result["confirmed"],
        "calls": result["calls"],
        "confirmed_chapters": result["confirmed_chapters"],
        "contaminated_terms": [t["source"]
                               for t in result["contaminated_terms"]],
        "errors": result["errors"],
        "report": str(out_path),
    })
    _run_end(project_dir, "verify", "completed" if not result["confirmed_chapters"]
             else "findings",
             {"findings": [len(result["confirmed_chapters"])]})

    print(f"[verify] {result['examined']} chapter(s) examined, "
          f"{result['flagged']} flagged by the deterministic stage, "
          f"{result['confirmed']} term/chapter finding(s) confirmed by the "
          f"model stage across {result['calls']} call(s)")
    print(f"[verify] report: {out_path}")
    for chapter in result["confirmed_chapters"]:
        terms = [f["source"] for record in result["chapters"]
                 if record["chapter"] == chapter
                 for f in record["findings"] if f["mistranslates"]]
        print(f"[verify] {chapter} -> needs-review: forcing "
              f"{', '.join(repr(t) for t in terms)} mistranslates this chapter")
    for term in result["contaminated_terms"]:
        print(f"[verify] glossary contamination: {term['source']!r} pinned as "
              f"{term['pinned']!r} mistranslates in "
              f"{', '.join(term['chapters'])} - the entry itself is wrong, so "
              f"the next chapter translated against it repeats this")
    for error in result["errors"]:
        print(f"[warn] verify: {error}")
    if result["confirmed_chapters"]:
        _fail(f"verify: {len(result['confirmed_chapters'])} chapter(s) confirmed "
              "glossary drift - flagged needs-review")
        return 1
    if result["errors"]:
        _fail(f"verify: {len(result['errors'])} chapter(s) could not be checked")
        return 1
    print("[ok] verify: no confirmed glossary drift")
    return 0


def cmd_review_fix(args: argparse.Namespace, project_dir: Path) -> int:
    """Post-hoc fixer driver: parse the review report (config
    review_report_path) and run every machine-
    applicable finding as a glossary subcommand. Pure Python, no LLM calls.

    Two parser modes share the writer's vocabulary through
    review.command_for_finding():
      1. Explicit: - Command: bullets from a freshly-written report.
      2. Legacy synthesis: walk finding blocks when zero Command bullets exist
         (the project's pre-Step-2 reports).
    """
    if args.fix:
        raise CliError(
            "--fix applies to 'review glossary' only; not 'review fix'"
        )
    cfg = _load_config_lenient(project_dir)
    report_name = (
        args.glossary if args.glossary is not None
        else (cfg or {}).get("review_report_path", config.DEFAULTS["review_report_path"])
    )
    report_path = Path(report_name)
    if not report_path.is_absolute():
        report_path = (project_dir / report_path).resolve()
    if not report_path.is_file():
        raise CliError(f"report not found: {report_path}")

    if not getattr(args, "stale_ok", False) and fix.report_is_stale(project_dir, report_path):
        print("[review fix] report is stale (glossary changed since generation) - regenerate with review glossary")
        return 1

    try:
        specs, findings_count = fix.parse_report(report_path)
    except fix.FixError as exc:
        raise CliError(str(exc)) from exc

    if args.dry_run:
        try:
            g = glossary.load(project_dir)
        except (OSError, ValueError):
            g = None
        n_skip = 0
        seen: set[tuple] = set()
        for i, spec in enumerate(specs, 1):
            f = spec.finding
            tag = f.get("kind", "?")
            src = f.get("source", "?")
            line = " ".join(shlex.quote(t) for t in spec.argv)
            if any(
                tok == "--project" or tok.startswith("--project=")
                for tok in spec.argv
            ):
                n_skip += 1
                print(f"[review fix] [{i}] SKIP (command overrides --project): {line}")
                continue
            reason = fix.static_skip_reason(spec.argv, g)
            keys = fix.conflict_keys(spec.argv, g)
            if reason is None and keys and not keys.isdisjoint(seen):
                n_skip += 1
                source = sorted(keys & seen)[0][1]
                print(f"[review fix] [{i}] SKIP (conflicting command for '{source}' (already queued)): {line}")
            elif reason is not None:
                n_skip += 1
                print(f"[review fix] [{i}] SKIP ({reason}): {line}")
            else:
                seen |= keys
                print(f"[review fix] [{i}] {tag} {src}: {line}")
        needs_decision = max(findings_count - (len(specs) - n_skip), 0)
        print(
            f"[review fix] dry-run: {len(specs)} command(s)"
            + (f", {n_skip} would be skipped (invalid or conflicting)" if n_skip else "")
            + f", {needs_decision} finding(s) need a decision"
        )
        return 0

    result = fix.run_commands(
        project_dir, SCRIPT_DIR / "translate.py", specs,
        exit_on_error=bool(args.exit_on_error),
    )
    applied = result["applied"]
    noop = result["noop"]
    failed = result["failed"]
    invalid = result["skipped_invalid"]
    conflict = result["skipped_conflict"]
    changed_chapters = result["changed_chapters"]
    needs_decision = max(findings_count - result["specs_run"], 0)

    logger.log_event(project_dir, {
        "event": "review_fix",
        "specs_run": result["specs_run"],
        "applied": applied,
        "noop": noop,
        "failed": failed,
        "skipped_invalid": invalid,
        "skipped_conflict": conflict,
        "changed_chapters": changed_chapters,
        "needs_decision": needs_decision,
    })

    print(
        f"[review fix] applied {applied} / no-op {noop} / failed {failed}"
        f" / skipped {invalid} / conflict {conflict} of {result['specs_run']} command(s); "
        f"{needs_decision} finding(s) need a decision"
    )

    if changed_chapters:
        _maybe_autobuild(
            project_dir, _load_config_lenient(project_dir),
            "review fix", True,
        )

    drift = 0
    if applied and not getattr(args, "dry_run", False):
        terms = fix.changed_sources(result["argv"])
        if terms:
            drift = _run_cascade_verify(
                args, project_dir, _load_config_lenient(project_dir) or config.DEFAULTS,
                terms, "review fix")

    if failed:
        return 1
    return drift


def cmd_review_notes(args: argparse.Namespace, project_dir: Path) -> int:
    """Advisory audit of EXISTING translator's notes (notes/<stem>.json):
    the deterministic misanchored tier (anchor re-resolution, no model) plus
    the reviewer-model tier judging whether each note earns its place.
    Always exits 0 on a completed run -- findings are advisory-only (hand
    edits to the sidecars), so there is no `--fix` and no exit-1-on-warns
    path here, unlike `review glossary`."""
    if args.fix:
        raise CliError("--fix applies to 'review glossary' only; not 'review notes'")
    cfg = _load_config(project_dir)
    batch_size = int(args.batch_size) if args.batch_size is not None else None
    if batch_size is not None and batch_size < 1:
        raise CliError("--batch-size must be a positive integer")
    _run_start(project_dir, cfg, None, "review", subject="notes",
               chapters=args.chapters)
    review_notes.review_notes(
        project_dir, cfg, chapters=args.chapters, batch_size=batch_size
    )
    vcs.commit(project_dir, "review: notes audit")
    _run_end(project_dir, "review", "completed")
    return 0


def cmd_review(args: argparse.Namespace, project_dir: Path) -> int:

    rejected = {
        "glossary": ("chapters", "glossary", "dry_run", "exit_on_error",
                     "stale_ok", "no_verify", "strict"),
        "notes": ("glossary", "dry_run", "exit_on_error", "stale_ok",
                  "no_verify", "strict"),
        "fix": ("chapters", "batch_size"),
    }.get(args.subject, ())
    for dest in rejected:
        given = (
            getattr(args, dest, None) is not None
            if dest in ("chapters", "glossary", "batch_size")
            else bool(getattr(args, dest, False))
        )
        if given:
            raise CliError(
                f"--{dest.replace('_', '-')} does not apply to 'review {args.subject}'"
            )

    if args.subject == "fix":
        return cmd_review_fix(args, project_dir)
    if args.subject == "notes":
        return cmd_review_notes(args, project_dir)
    cfg = _load_config(project_dir)
    batch_size = (
        int(args.batch_size) if args.batch_size is not None
        else config.get_number(cfg, "review_batch_size")
    )
    if batch_size < 1:
        raise CliError("--batch-size must be a positive integer")
    _probe_glossary(project_dir)
    g = glossary.load(project_dir)
    _run_start(project_dir, cfg, None, "review", subject="glossary",
               entries=len(g.get("terms", [])), batch_size=batch_size)
    if not g.get("terms"):
        print("[ok] glossary is empty - nothing to review")
        _run_end(project_dir, "review", "completed")
        return 0

    terms = g.get("terms", [])
    n_batches = -(-len(terms) // batch_size)
    print(
        f"[glossary] review: {len(terms)} entries"
        + f" ({n_batches} model batch(es) of up to {batch_size})"
    )
    result = review.review_glossary(project_dir, cfg, batch_size)
    batches = result["batches"]
    translations = {
        str(e.get("source", "")): str(e.get("translation", "")) for e in g.get("terms", [])
    }
    findings = result["findings"]
    for f in findings:
        line = (
            f"[glossary] {f['severity']} '{f['source']}' -> "
            f"'{translations.get(f['source'], '?')}': {f['kind']} - {f['reason']}"
        )
        if f.get("suggestion"):
            line += f" (suggest: {f['suggestion']})"
        print(line)

    applied: list[dict] = []
    skipped: list[dict] = []
    if args.fix:
        fixes = review.apply_fixes(project_dir, findings)
        applied, skipped = fixes["applied"], fixes["skipped"]
        for a in applied:
            print(f"[glossary] fixed '{a['source']}': {a['field']} '{a['old']}' -> '{a['new']}'")
        for s in skipped:
            print(f"[glossary] warn fix skipped for '{s['source']}' ({s['field']}): {s['reason']}")

    outstanding = review.outstanding_filter(applied)

    warns = sum(1 for f in findings if f["severity"] == "warn" and outstanding(f))
    infos = sum(1 for f in findings if f["severity"] == "info" and outstanding(f))
    logger.log_event(project_dir, {
        "event": "glossary_review",
        "entries": result["entries"],
        "batches": batches,
        "batch_errors": result["batch_errors"],
        "findings": findings,
        "applied": applied,
        "skipped": skipped,
    })
    print(f"[glossary] review: {result['entries']} entries, {warns} warn / {infos} info findings")
    report_path = review.write_report(
        project_dir,
        findings=findings, terms=terms, applied=applied, skipped=skipped,
        ran_fix=bool(args.fix), batches=batches,
        batch_errors=result["batch_errors"], cfg=cfg,
    )
    print(f"[glossary] report: {report_path}")
    subject = "review: glossary audit"
    if args.fix and applied:
        subject += f" ({len(applied)} fix(es) applied)"
    vcs.commit(project_dir, subject)
    _run_end(project_dir, "review", "completed" if not warns else "findings",
             {"findings": [warns]})
    if warns:
        _fail(f"glossary review: {warns} finding(s) need attention")
        return 1
    print("[ok] glossary review complete")
    return 0


def cmd_util(args: argparse.Namespace, project_dir: Path) -> int:
    if args.action != "replace":
        raise CliError(f"unknown util action: {args.action}")
    source = args.source.strip()
    target = args.target.strip()
    if not source or not target:
        raise CliError("--source and --target must be non-empty")
    manifest = _load_manifest(project_dir)
    cfg = _load_config_lenient(project_dir)
    prefix = "[dry-run] " if args.dry_run else ""
    print(f"{prefix}[util] replace '{source}' -> '{target}'")
    try:
        result = replace.replace_chapters(
            project_dir, manifest, source, target, dry_run=args.dry_run
        )
    except replace.ReplaceError as exc:
        raise CliError(str(exc)) from exc
    _print_replacement(result, args.dry_run, source)
    if not args.dry_run:
        vcs.commit(project_dir, f"util replace: '{source}' -> '{target}'")
        _maybe_autobuild(project_dir, cfg, "util replace", result["changed"] > 0)
    return 0


def cmd_glossary(args: argparse.Namespace, project_dir: Path) -> int:
    """Dispatch on args.action: replace / set / merge / retire / search / count."""
    if args.action == "replace":
        return _cmd_glossary_replace(args, project_dir)
    if args.action == "set":
        return _cmd_glossary_set(args, project_dir)
    if args.action == "merge":
        return _cmd_glossary_merge(args, project_dir)
    if args.action == "retire":
        return _cmd_glossary_retire(args, project_dir)
    if args.action == "search":
        return _cmd_glossary_search(args, project_dir)
    if args.action == "count":
        return _cmd_glossary_count(args, project_dir)
    if args.action == "context":
        return cmd_glossary_context(args, project_dir)
    raise CliError(f"unknown glossary action: {args.action}")


def cmd_glossary_expand(args: argparse.Namespace, project_dir: Path) -> int:
    """Re-run GLOSSARY_EXPAND for already-translated chapters.

    The deliberate regeneration path for a stage whose in-pipeline failure is
    only a warning (`[warn] glossary expansion failed - continuing`): it reads
    the source + existing translation, proposes terms through the same helper
    the stage uses, and merges them into glossary.json. Translated text is
    never rewritten. Per-chapter failures are reported and counted; a provider
    outage (LLMExhausted) still aborts the whole command so it can resume.
    """
    cfg = _load_config(project_dir)
    manifest = _load_manifest(project_dir)
    _probe_glossary(project_dir)
    files = util.parse_range(args.chapters, manifest)
    _run_start(project_dir, cfg, manifest, "glossary expand",
               chapters=len(files))
    paths = project.paths(project_dir)
    template = templates._load_template(paths["templates"], "glossary_expand.md")
    merge_template = templates._load_template(paths["templates"], "glossary_merge.md")
    g = glossary.load(project_dir)
    applied: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    for file in files:
        entry = project.find_entry(manifest, file)
        if entry is None:
            print(f"[glossary] {file}: [warn] skipped - not in the manifest")
            skipped.append(file)
            continue
        if not (paths["source"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - source chapter missing")
            skipped.append(file)
            continue
        if not (paths["translated"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - not translated yet")
            skipped.append(file)
            continue
        tag = f"[CHAPTER_{int(entry.get('number', 0)):04d}]"
        try:
            ctx = growth.glossary_expand_context(project_dir, cfg, file, g)
            got, _skipped_terms = growth.expand_glossary_terms(
                project_dir, cfg, file, int(entry.get("order", 0)), tag, g,
                template, merge_template, ctx)
            glossary.save(project_dir, g)
        except pipeline.PipelineError:
            # Keep whatever the call applied before the outage; a resume will
            # re-propose and merge idempotently.
            glossary.save(project_dir, g)
            _run_end(project_dir, "glossary expand", "failed")
            raise
        except Exception as exc:
            print(f"[glossary] {file}: [warn] expansion failed: "
                  f"{type(exc).__name__}: {exc}")
            failed.append(file)
            continue
        print(f"[glossary] {file}: applied {len(got)} term(s)")
        applied.append(file)
    _run_end(project_dir, "glossary expand", "completed",
             {"expanded": applied, "skipped": skipped, "failed": failed})
    print(f"[ok] glossary expand: {len(applied)} chapter(s) expanded, "
          f"{len(skipped)} skipped, {len(failed)} failed")
    if failed:
        _fail("glossary expand: failed for " + ", ".join(failed))
        return 1
    if not applied:
        _fail("glossary expand: no eligible translated chapters in range")
        return 1
    return 0


def cmd_glossary_context(args: argparse.Namespace, project_dir: Path) -> int:
    """Write a story context for the glossary terms that lack one.

    The terms pinned before the context field existed carry none, and the
    translator never sees one - the context is the sentence that tells a
    later chapter how this story uses a term, which is what stops it
    rendering that term a second way.

    This command walks the chapters, asks the model for a context for the
    terms that occur in them and still have none, and writes what it
    gets. It only ever ADDS a context: a term that already has one keeps
    it, and the term's pin, variants and alternative renderings are never
    touched.
    """
    cfg = _load_config(project_dir)
    manifest = _load_manifest(project_dir)
    paths = project.paths(project_dir)
    g = glossary.load(project_dir)
    pending = growth.pending_context_terms(g)
    if not pending:
        print("[ok] every glossary term already carries a context")
        return 0
    files = util.parse_range(args.chapters, manifest)
    if not files:
        raise CliError("no chapters in range")
    template = templates._load_template(paths["templates"], "glossary_context.md")
    _run_start(project_dir, cfg, manifest, "glossary context",
               chapters=len(files))
    written = 0
    failed: list[str] = []
    for file in files:
        entry = project.find_entry(manifest, file)
        if entry is None:
            print(f"[glossary] {file}: [warn] skipped - not in the manifest")
            continue
        if not (paths["source"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - source chapter missing")
            continue
        if not (paths["translated"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - not translated yet")
            continue
        still_pending = growth.pending_context_terms(g)
        if not still_pending:
            break
        tag = f"[CHAPTER_{int(entry.get('number', 0)):04d}]"
        try:
            ctx = growth.glossary_context_context(
                project_dir, cfg, file, g, still_pending)
            prompt = templates.fill(template, ctx, "glossary_context.md")
            resp = chat._chat(project_dir, cfg, "glossary", prompt,
                                  json_schema=schemas.CONTEXTS_SCHEMA,
                                  chapter=file)
            data = llm_extract.extract_json(resp)
            contexts = data.get("contexts") if isinstance(data, dict) else None
            if not isinstance(contexts, list):
                raise ValueError("contexts is not a list")
            applied, _skipped = growth.apply_contexts(g, contexts)
            glossary.save(project_dir, g)
        except pipeline.PipelineError:
            glossary.save(project_dir, g)
            _run_end(project_dir, "glossary context", "failed")
            raise
        except Exception as exc:
            print(f"[glossary] {file}: [warn] context failed: "
                  f"{type(exc).__name__}: {exc}")
            failed.append(file)
            continue
        written += applied
        print(f"{tag} [ok] wrote {applied} context(s)")
    left = growth.pending_context_terms(g)
    _run_end(project_dir, "glossary context", "completed",
             {"written": written, "failed": failed})
    print(f"[ok] glossary context: wrote {written} context(s); "
          f"{len(left)} term(s) still carry none")
    if failed:
        _fail("glossary context: failed for " + ", ".join(failed))
        return 1
    return 0


def _flip_confirmed(project_dir: Path, manifest: list[dict],
                    confirmed: list[str]) -> None:
    """Mark every confirmed chapter needs-review in the manifest, in memory.

    The one write a verify result performs on project state, shared by the
    `verify` command and the cascade check so the two can never disagree about
    which chapters a confirmation re-translates. A chapter the manifest does
    not list cannot be flipped and is reported rather than invented.

    The manifest is saved by the caller, and only when `confirmed` is
    non-empty: a scan that confirmed nothing must not rewrite the file.
    """
    known = {entry.get("file") for entry in manifest}
    for chapter in confirmed:
        if chapter not in known:
            print(f"[warn] verify: {chapter} is not in the manifest - "
                  "confirmed, but its status cannot be flipped")
            continue
        project.set_status(manifest, chapter, "needs-review")


def _chapters_with_term(project_dir: Path, terms: list[str]) -> set[str]:
    """The chapters whose SOURCE contains any of the given glossary terms.

    This is the cascade check's scope, and it is the same question stage 1
    asks -- matched with glossary.count_in_text, the deterministic counter the
    balance advisory and the `glossary count` command already use -- rather
    than a second notion of "contains" that could disagree with it.

    Source-side, not translation-side: verify's stage 1 matches a chapter's
    SOURCE against the glossary and then asks how the translation rendered the
    matched terms, so a chapter the edited term never appears in is one verify
    would scan and find nothing about. An edited term that occurs nowhere
    yields an empty set, and the caller skips the scan entirely rather than
    paying for a whole-book pass that has no subject."""
    needles = [t for t in terms if t]
    if not needles:
        return set()
    entry = {"source": needles[0], "variants": needles[1:]}
    hits: set[str] = set()
    for chapter in project.discover(project_dir):
        try:
            _frontmatter, body = project.read_chapter(chapter.path)
        except (OSError, ValueError):
            continue
        if glossary.count_in_text(entry, body):
            hits.add(chapter.file)
    return hits


def _run_cascade_verify(args: argparse.Namespace, project_dir: Path,
                        cfg: dict, terms: list[str], origin: str) -> int:
    """Run the scoped drift scan after a glossary change; return an exit code.

    A confirmation here means exactly what it means to the `verify` command,
    and the chapter is treated the same way: it is flipped to `needs-review`
    through the shared _flip_confirmed, behind the same "only when something
    was confirmed" guard on the manifest save. An edit that drifts is drift the
    manual command would have found anyway, and a chapter left `translated`
    hides a finding whose only remedy is re-translating it.

    Two artifacts it deliberately does not write. It writes no
    `logs/verify.jsonl`, because verify_project() never writes it -- the JSONL
    is cmd_verify's, a whole-book result set of one line per chapter examined,
    and a scoped cascade has no path to it. And it writes no `glossary.json`,
    because that file feeds the translator's pinned-terms list: a confirmed
    entry is reported as a contamination record for a human to act on.

    Its findings are logged as the `verify_cascade` trace event, the separate
    artifact this check has always reported to.

    0 unless --strict turned a confirmation into a failure, so the default is
    advisory: an existing automation call that edits the glossary keeps exiting
    0 even when the scan finds drift, because --strict governs the exit code
    and nothing else. Flipping a chapter is not an exit-code decision.
    --no-verify opts out of the scan and the flip together.

    No chapters containing the term means no subject for the scan: the edited
    term reaches no translated chapter, so there is nothing it could have
    contaminated and no call is made."""
    if getattr(args, "no_verify", False):
        return 0
    affected = _chapters_with_term(project_dir, terms)
    if not affected:
        print(f"[verify] cascade check after {origin}: "
              f"{', '.join(repr(t) for t in terms)} occurs in no chapter - "
              f"nothing to re-check")
        return 0
    result = verify_mod.verify_project(project_dir, cfg, chapters=affected)
    confirmed = result["confirmed_chapters"]
    print(f"[verify] cascade check after {origin}: {len(affected)} chapter(s) "
          f"carry the edited term, {result['flagged']} flagged by the "
          f"deterministic stage, {result['confirmed']} term/chapter "
          f"finding(s) confirmed across {result['calls']} call(s)")
    live = glossary.load(project_dir)
    for term in terms:
        if term and glossary.find(live, term) is None:
            print(f"[verify] {term!r} is no longer a pinned glossary term, so "
                  f"the deterministic stage has nothing to match it against; "
                  f"those chapters were re-checked against the glossary as it "
                  f"now stands")
    if confirmed:
        manifest = _load_manifest(project_dir)
        _flip_confirmed(project_dir, manifest, confirmed)
        project.save_manifest(project_dir, manifest)
    for chapter in confirmed:
        print(f"[warn] verify: {chapter} -> needs-review: forcing "
              f"the edited rendering mistranslates this chapter")
    for term in result["contaminated_terms"]:
        print(f"[warn] verify: glossary contamination: {term['source']!r} "
              f"pinned as {term['pinned']!r} mistranslates in "
              f"{', '.join(term['chapters'])} - the entry itself is wrong, so "
              f"the next chapter translated against it repeats this")
    for error in result["errors"]:
        print(f"[warn] verify: {error}")
    logger.log_event(project_dir, {
        "event": "verify_cascade",
        "origin": origin,
        "terms": terms,
        "chapters": sorted(affected),
        "examined": result["examined"],
        "flagged": result["flagged"],
        "confirmed": result["confirmed"],
        "calls": result["calls"],
        "confirmed_chapters": confirmed,
        "errors": result["errors"],
    })
    if confirmed and getattr(args, "strict", False):
        _fail(f"{origin}: {len(confirmed)} chapter(s) confirmed glossary drift "
              f"from this change (--strict)")
        return 1
    return 0


def _cmd_glossary_replace(args: argparse.Namespace, project_dir: Path) -> int:
    """Behaviorally identical to the pre-step-1 `glossary replace`; --no-build
    only short-circuits the post-success auto epub build."""
    _probe_glossary(project_dir)
    cfg = _load_config_lenient(project_dir)
    prefix = "[dry-run] " if args.dry_run else ""
    try:
        result = replace.glossary_replace(
            project_dir, args.source, args.translation,
            dry_run=args.dry_run, keep_alt=bool(args.keep_alt),
        )
    except replace.ReplaceError as exc:
        raise CliError(str(exc)) from exc
    gz = result["glossary"]
    if gz["noop"]:
        print(f"[glossary] noop: '{gz['source']}' already translates as '{gz['new']}'")
        return 0
    if args.keep_alt:
        alt_note = " (alt_translations kept)"
    elif gz["pruned_alt"]:
        alt_note = f" (pruned alt: {', '.join(gz['pruned_alt'])})"
    else:
        alt_note = ""
    print(f"{prefix}[glossary] '{gz['source']}' translation: "
          f"'{gz['old']}' -> '{gz['new']}'{alt_note}")
    _print_replacement(result["chapters"], args.dry_run, gz["old"])
    if not args.dry_run:
        vcs.commit(project_dir, f"glossary replace: '{gz['source']}' -> '{gz['new']}'")
        if not args.no_build:
            _maybe_autobuild(
                project_dir, cfg, "glossary replace", result["chapters"]["changed"] > 0
            )
        return _run_cascade_verify(
            args, project_dir, cfg or config.DEFAULTS, [gz["source"]],
            "glossary replace")
    return 0


def _cmd_glossary_set(args: argparse.Namespace, project_dir: Path) -> int:
    """Atomic multi-field metadata edit on a single entry; idempotent and
    metadata-only (never rewrites chapters -- use `glossary replace` for that).
    A no-op diff exits 0 without saving."""
    _probe_glossary(project_dir)
    g = glossary.load(project_dir)
    entry = glossary.find(g, args.source)
    if entry is None:
        raise CliError(f"no glossary entry for '{args.source}'")
    if not any([
        args.translation is not None,
        args.definition is not None,
        args.context is not None,
        args.category is not None,
        args.add_variant,
        args.remove_variant,
        args.alt_translations is not None,
        args.add_alt,
        args.remove_alt,
    ]):
        raise CliError(
            "glossary set requires at least one of "
            "--translation/--definition/--context/--category/--add-variant/"
            "--remove-variant/--alt-translations/--add-alt/--remove-alt"
        )
    try:
        new_entry, changes = glossary.set_fields(
            entry,
            translation=args.translation,
            definition=args.definition,
            context=args.context,
            category=args.category,
            add_variant=args.add_variant,
            remove_variant=args.remove_variant,
            alt_translations=args.alt_translations,
            add_alt=args.add_alt,
            remove_alt=args.remove_alt,
        )
    except ValueError as exc:
        raise CliError(str(exc)) from exc
    if not changes:
        print(f"[glossary] noop: set '{args.source}': already up-to-date")
        return 0
    entry.update(new_entry)
    glossary.save(project_dir, g)
    for field, old_v, new_v in changes:
        print(f"[glossary] set '{args.source}': {field} "
              f"{old_v!r} -> {new_v!r}")
    if entry.get("category") == "unit":
        warn = glossary.unit_translation_warning(args.source, entry.get("translation"))
        if warn is not None:
            print(f"[warn] {warn}")
    vcs.commit(project_dir, f"glossary set: {args.source}")
    return _run_cascade_verify(
        args, project_dir, _load_config_lenient(project_dir) or config.DEFAULTS,
        [str(entry.get("source") or args.source)], "glossary set")


def _cmd_glossary_merge(args: argparse.Namespace, project_dir: Path) -> int:
    """Fold --remove into --keep (variants/alts/definition unioned); append
    --remove to top-level 'retired'. Already-retired --remove is a friendly
    no-op exit 0; --keep == --remove is a usage error."""
    if args.keep == args.remove:
        raise CliError(
            f"--keep and --remove must be distinct ('{args.keep}')"
        )
    _probe_glossary(project_dir)
    g = glossary.load(project_dir)
    if args.remove in glossary.retired_sources(g):
        print(f"[glossary] noop: merge: '{args.remove}' already retired")
        return 0
    try:
        kept, removed_key, variants_added, alt_added, def_filled = (
            glossary.merge_entries(g, args.keep, args.remove, remove_literal=args.remove)
        )
    except ValueError as exc:
        raise CliError(str(exc)) from exc
    glossary.save(project_dir, g)
    extras = []
    extras.append(f"variants +{variants_added}")
    extras.append(f"alt +{alt_added}")
    if def_filled:
        extras.append("definition filled")
    print(f"[glossary] merged '{removed_key}' into '{kept.get('source')}' "
          f"({', '.join(extras)})")
    vcs.commit(project_dir, f"glossary merge: '{removed_key}' into '{kept.get('source')}'")
    return _run_cascade_verify(
        args, project_dir, _load_config_lenient(project_dir) or config.DEFAULTS,
        [str(kept.get("source") or args.keep), str(removed_key or args.remove)],
        "glossary merge")


def _cmd_glossary_retire(args: argparse.Namespace, project_dir: Path) -> int:
    """Single-source retire. Distinguishes 'already retired' (no-op exit 0)
    from 'no matching entry' (exit 2) -- glossary.retire() collapses both."""
    _probe_glossary(project_dir)
    g = glossary.load(project_dir)
    if args.source in glossary.retired_sources(g):
        print(f"[glossary] noop: already retired: {args.source}")
        return 0
    removed = glossary.retire(project_dir, [args.source], source_literal=args.source)
    if not removed:
        raise CliError(f"no glossary entry for '{args.source}'")
    print(f"[glossary] retired: {args.source}")
    vcs.commit(project_dir, f"glossary retire: {args.source}")
    return _run_cascade_verify(
        args, project_dir, _load_config_lenient(project_dir) or config.DEFAULTS,
        [str(removed[0] if removed else args.source)], "glossary retire")


def _cmd_glossary_search(args: argparse.Namespace, project_dir: Path) -> int:
    """Read-only lookup: case-insensitive substring plus fuzzy Levenshtein
    (<= --max-distance, default: config fuzzy_max_distance) across
    source/variants/translation/alt_translations. Exit 0 with matches, 1 with
    none (grep convention)."""
    cfg = _load_config_lenient(project_dir)
    if args.max_distance is not None:
        max_distance = int(args.max_distance)
    elif cfg is None or "fuzzy_max_distance" not in cfg:
        max_distance = int(config.DEFAULTS["fuzzy_max_distance"])
    else:
        max_distance = int(config.get_number(cfg, "fuzzy_max_distance"))
    if max_distance < 0:
        raise CliError("--max-distance must be >= 0")
    term = args.term.strip()
    if not term:
        raise CliError("search term must be non-empty")
    _probe_glossary(project_dir)
    g = glossary.load(project_dir)
    result = glossary.search(g, term, max_distance=max_distance)
    matches = result["matches"]
    retired = result["retired"]

    if not matches:
        for src, distance in retired:
            note = f" (distance {distance})" if distance > 0 else ""
            print(f"[glossary] retired match: '{src}'{note}")
        print(f"[glossary] no matches for '{term}'")
        return 1

    n = len(matches)
    note = f" (fuzzy distance <= {max_distance})" if max_distance > 0 else ""
    print(f"[glossary] {n} match{'es' if n != 1 else ''} for '{term}'{note}")
    for match in matches:
        entry = match["entry"]
        source = entry.get("source") or ""
        translation = entry.get("translation") or ""
        category = entry.get("category") or "other"
        bits = []
        for kind, text, distance in match["hits"]:
            label = kind if kind in ("source", "translation") else f"{kind} '{text}'"
            bits.append(
                f"= {label}" if distance == 0 else f"~ {label} (distance {distance})"
            )
        print(f"  {source} -> {translation} [{category}]  {'; '.join(bits)}")
    for src, distance in retired:
        note = f" (distance {distance})" if distance > 0 else ""
        print(f"[glossary] retired match: '{src}'{note}")
    return 0


def _cmd_glossary_count(args: argparse.Namespace, project_dir: Path) -> int:
    """Read-only significance check: count TERM (+ --variants) occurrences
    across the source chapters and judge the total against the significance
    threshold (default: config min_term_occurrences). Exit 0 at or above the
    threshold, 1 below it."""
    cfg = _load_config_lenient(project_dir)
    if args.min is not None:
        threshold = int(args.min)
    elif cfg is None or "min_term_occurrences" not in cfg:
        threshold = int(config.DEFAULTS["min_term_occurrences"])
    else:
        threshold = int(config.get_number(cfg, "min_term_occurrences"))
    if threshold < 0:
        raise CliError("--min must be >= 0")
    term = args.term.strip()
    if not term:
        raise CliError("glossary count: TERM must be non-empty")
    variants = [v.strip() for v in (args.variants or "").split(",") if v.strip()]

    discovered = project.discover(project_dir)
    chapters = None
    if args.chapters:
        entries = [{"file": c.file, "number": c.number}
                   for c in discovered]
        picked = set(util.parse_range(args.chapters, entries))
        chapters = [c for c in discovered if c.file in picked]
    scanned = len(chapters or discovered)

    try:
        total, hits = glossary.count_term_in_chapters(
            project_dir, term, variants, chapters=chapters
        )
    except ValueError as exc:
        raise CliError(f"cannot count - {exc}") from exc
    note = f" (+{len(variants)} variant(s))" if variants else ""
    print(f"[glossary] count '{term}'{note} across {scanned} chapter(s)")
    for file, count in hits:
        print(f"[glossary] {file}: {count}")
    print(f"[glossary] total: {total} occurrence(s) in {len(hits)}/{scanned} chapter(s)")
    if total >= threshold:
        print(f"[ok] '{term}' meets the significance threshold (min {threshold})")
        return 0
    print(f"[warn] '{term}' is below the significance threshold: {total} < {threshold}")
    return 1


def cmd_build_epub(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = _load_config(project_dir)
    novel_info = _load_novel_info(project_dir)

    try:
        epub_path, ok, output = epub.build(project_dir, novel_info, cfg, bool(args.skip_check))
    except Exception as exc:
        _fail(f"epub build failed: {type(exc).__name__}: {exc}")
        return 2

    print(f"[ok] epub: {epub_path}")
    if output and str(output).strip():
        print(str(output).rstrip())
    if ok is None:
        print("[warn] epubcheck skipped")
        return 0
    if ok:
        print("[ok] epubcheck passed")
        return 0
    _fail("epubcheck failed")
    return 1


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
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("ping", parents=[common], allow_abbrev=False,
                       help="check provider endpoints and resolved models")
    p.set_defaults(func=cmd_ping)

    p = sub.add_parser("seed", parents=[common], allow_abbrev=False,
                       help="seed the glossary from asset catalogues")
    p.add_argument("--min-count", type=int, default=None, help="minimum term count in source text")
    p.add_argument("--catalogue", action="append", default=None, metavar="PATH",
                   help="explicit catalogue path (repeatable; bypasses language filter)")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser(
        "migrate", parents=[common], allow_abbrev=False,
        help="upgrade a project to the current skill version (walks per-version migration scripts)")
    p.add_argument("--force", action="store_true",
                   help="overwrite templates that differ from the shipped ones")
    p.add_argument("--dry-run", action="store_true",
                   help="report what would change without writing")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("profile", parents=[common], allow_abbrev=False,
                       help="regenerate the style profile for an initialized project")
    p.add_argument("--chapters", type=int, default=None, metavar="N",
                   help="chapters to sample (default: config style_sample_chapters)")
    p.add_argument("--chars", type=int, default=None, metavar="N",
                   help="approx. source characters to include (default: config style_sample_chars)")
    p.set_defaults(func=cmd_profile)

    p = sub.add_parser("styles", parents=[common], allow_abbrev=False,
                       help="list available translation style presets")
    p.set_defaults(func=cmd_styles)

    p = sub.add_parser("status", parents=[common], allow_abbrev=False,
                       help="show per-chapter pipeline status")
    p.add_argument("--why", action="store_true",
                   help="show recent feedback for every needs-review chapter")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("sync", parents=[common], allow_abbrev=False,
                       help="re-scan source/ for new or removed chapters and rebuild the manifest")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("sync-config", parents=[common], allow_abbrev=False,
                       help="report how this project's config resolves across its "
                            "three layers (writes nothing)")
    p.set_defaults(func=cmd_sync_config)

    p = sub.add_parser("translate", parents=[common], allow_abbrev=False,
                       help="run the translation pipeline on chapters")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--chapters", metavar="SPEC",
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    g.add_argument("--next", type=int, metavar="N", help="next N untranslated chapters")
    p.add_argument("--force", action="store_true", help="retranslate even if already translated")
    p.add_argument("--no-verify", dest="no_verify", action="store_true",
                   help="skip the glossary over-binding investigation after a FAITH rejection")
    p.set_defaults(func=cmd_translate)

    p = sub.add_parser("retry", parents=[common], allow_abbrev=False,
                       help="wipe chapter artifacts and translate from scratch")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--chapters", metavar="SPEC",
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    g.add_argument("--failed", action="store_true",
                   help="retry every needs-review chapter (max attempts reached)")
    p.add_argument("--no-verify", dest="no_verify", action="store_true",
                   help="skip the glossary over-binding investigation after a FAITH rejection")
    p.set_defaults(func=cmd_retry)

    p = sub.add_parser("mark", parents=[common], allow_abbrev=False,
                       help="force a chapter status")
    p.add_argument("--chapters", metavar="SPEC", required=True, help="chapter spec")
    p.add_argument("--status", required=True, choices=list(MARK_STATUSES))
    p.set_defaults(func=cmd_mark)

    p = sub.add_parser(
        "tn", parents=[common], allow_abbrev=False,
        help="re-evaluate translator's notes on already-translated chapters (writes the notes/ sidecar)")
    p.add_argument("--chapters", metavar="SPEC", required=True,
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    p.add_argument("--dry-run", action="store_true",
                   help="run the annotator evaluation but write nothing (LLM calls still happen)")
    p.add_argument("--no-build", action="store_true",
                   help="skip the post-run auto epub rebuild")
    p.set_defaults(func=cmd_tn)

    p = sub.add_parser(
        "recap", parents=[common], allow_abbrev=False,
        help="regenerate the rolling story-so-far recap for already-translated chapters")
    p.add_argument("--chapters", metavar="SPEC", required=True,
                   help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    p.set_defaults(func=cmd_recap)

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
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("verify", parents=[common], allow_abbrev=False,
                       help="whole-book glossary-drift scan: does a pinned rendering mistranslate where it appears? (advisory; flags chapters needs-review, never rewrites text)")
    p.add_argument("--out", metavar="PATH", default=None,
                   help="where to write the JSONL report (default: logs/verify.jsonl; a relative path resolves against the project)")
    p.set_defaults(func=cmd_verify)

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
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("util", parents=[common], allow_abbrev=False,
                       help="maintenance utilities (replace: rewrite a term across translated chapters)")
    p.add_argument("action", choices=["replace"], help="utility to run")
    p.add_argument("--source", required=True, metavar="TEXT",
                   help="text to replace (smart phrase match: case-insensitive, hyphen/space, inflections)")
    p.add_argument("--target", required=True, metavar="TEXT", help="replacement text")
    p.add_argument("--dry-run", action="store_true",
                   help="report what would change without writing")
    p.set_defaults(func=cmd_util)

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
    pr.set_defaults(func=cmd_glossary)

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
    ps.set_defaults(func=cmd_glossary)

    pm = gloss_sub.add_parser("merge", parents=[nested, cascade], allow_abbrev=False,
                              help="merge --remove into --keep; retire --remove")
    pm.add_argument("--keep", required=True, metavar="TERM",
                    help="source of the entry to keep (variants/alts unioned into)")
    pm.add_argument("--remove", required=True, metavar="TERM",
                    help="source of the entry to absorb (also appended to 'retired')")
    pm.set_defaults(func=cmd_glossary)

    pt = gloss_sub.add_parser("retire", parents=[nested, cascade], allow_abbrev=False,
                              help="retire a single source from the glossary")
    pt.add_argument("--source", required=True, metavar="TERM",
                    help="glossary source term to retire (matched by source or variants)")
    pt.set_defaults(func=cmd_glossary)

    pse = gloss_sub.add_parser("search", parents=[nested], allow_abbrev=False,
                               help="find entries by source or translation (substring + fuzzy)")
    pse.add_argument("term", metavar="TERM",
                     help="text to look for in source, variants, translation and alts")
    pse.add_argument("--max-distance", type=int, default=None, metavar="N",
                     help="max Levenshtein distance for fuzzy matches (default: config fuzzy_max_distance; 0 = substring only)")
    pse.set_defaults(func=cmd_glossary)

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
    pc.set_defaults(func=cmd_glossary)

    pctx = gloss_sub.add_parser(
        "context", parents=[nested], allow_abbrev=False,
        help="write a story context for the glossary terms that lack one")
    pctx.add_argument("--chapters", metavar="SPEC", required=True,
                       help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    pctx.set_defaults(func=cmd_glossary_context)

    pex = gloss_sub.add_parser(
        "expand", parents=[nested], allow_abbrev=False,
        help="re-run glossary expansion for already-translated chapters (regenerates missed terms)")
    pex.add_argument("--chapters", metavar="SPEC", required=True,
                     help="chapter spec, e.g. 1,3-5,CHAPTER_0007.md")
    pex.set_defaults(func=cmd_glossary_expand)

    p = sub.add_parser("build-epub", parents=[common], allow_abbrev=False,
                       help="assemble translated chapters into an EPUB")
    p.add_argument("--skip-check", action="store_true", help="skip the epubcheck validation")
    p.set_defaults(func=cmd_build_epub)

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


def _log_jsonl(path: Path) -> list[dict]:
    """Every parseable object in one run file; a truncated line is skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    rows: list[dict] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _known_run_ids(project_dir: Path) -> list[dict]:
    """Every run this project has, newest first, scanning ALL THREE buckets
    and deduping on run_id.

    One run_id spans its tier-1 file, every chapter's tier-2 file and the
    project bucket, so selecting a run selects the whole run. A literal
    per-file listing would make every multi-chapter run look ambiguous.
    The root bucket has no index, so its metadata comes from the filename."""
    found: dict[str, dict] = {}

    def note(run_id: str, command: str, started: str | None,
             chapters: int | None) -> None:
        entry = found.setdefault(run_id, {
            "run_id": run_id, "command": command, "started": started,
            "chapters": chapters or 0})
        if started and (entry["started"] is None or started < entry["started"]):
            entry["started"] = started
        if entry["command"] in ("", command) and command:
            entry["command"] = command
        entry["chapters"] = max(entry["chapters"], chapters or 0)

    for path in sorted((project_dir / "logs").glob("run-*.jsonl")):
        run_id = path.name[len("run-"):-len(".jsonl")]
        rows = _log_jsonl(path)
        command = next((str(r.get("command")) for r in rows
                        if r.get("event") == "run_start" and r.get("command")), "")
        started = next((str(r.get("ts")) for r in rows if r.get("ts")), None)
        note(run_id, command, started, None)

    index = project_dir / "logs" / "project" / "index.jsonl"
    for row in _log_jsonl(index):
        run_id = row.get("run_id")
        if not isinstance(run_id, str):
            continue
        note(run_id, str(row.get("command") or ""), row.get("ts"),
             0 if row.get("phase") == "open" else None)

    chapters_dir = project_dir / "logs" / "chapters"
    if chapters_dir.is_dir():
        opens: dict[str, int] = {}
        starts: dict[str, str] = {}
        commands: dict[str, str] = {}
        for chapter_index in sorted(chapters_dir.glob("*/index.jsonl")):
            for row in _log_jsonl(chapter_index):
                run_id = row.get("run_id")
                if not isinstance(run_id, str):
                    continue
                if row.get("phase") != "open":
                    continue
                opens[run_id] = opens.get(run_id, 0) + 1
                starts.setdefault(run_id, str(row.get("ts") or ""))
                commands.setdefault(run_id, str(row.get("command") or ""))
        for run_id, count in opens.items():
            note(run_id, commands.get(run_id, ""), starts.get(run_id), count)

    return sorted(found.values(),
                  key=lambda e: (e["started"] or "", e["run_id"]), reverse=True)


def _select_run(available: list[dict], wanted: str) -> dict:
    """Exact run id, or a unique prefix. An unmatched or ambiguous value is a
    usage error that lists what is available -- a run id embeds a <pid> the
    user cannot know, so prefix matching has to be generous and precise."""
    exact = [e for e in available if e["run_id"] == wanted]
    if len(exact) == 1:
        return exact[0]
    matches = [e for e in available if e["run_id"].startswith(wanted)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise CliError(f"no run matches '{wanted}' - available: "
                       + (", ".join(e["run_id"] for e in available) or "(none)"))
    raise CliError(f"'{wanted}' matches {len(matches)} runs - use the full id: "
                   + ", ".join(e["run_id"] for e in matches))


def _chapter_run_ids(project_dir: Path, stems: list[str]) -> list[str]:
    """Run ids a set of chapters recorded, newest open first, with stale
    entries (index lines whose files retention has since removed) skipped.
    The project index is NOT included: it registers chapter-less runs."""
    found: dict[str, str] = {}
    for stem in stems:
        for row in _log_jsonl(logger.bucket_dir(project_dir, stem) / "index.jsonl"):
            if row.get("phase") != "open":
                continue
            run_id = row.get("run_id")
            if isinstance(run_id, str):
                found.setdefault(run_id, str(row.get("ts") or ""))
    ordered = sorted(found.items(), key=lambda kv: kv[1], reverse=True)
    return [run_id for run_id, _ in ordered
            if any((logger.bucket_dir(project_dir, stem) / f"run-{run_id}.jsonl").is_file()
                   for stem in stems)]


def cmd_logs(args: argparse.Namespace, project_dir: Path) -> int:
    """Print a chapter's (or a run's) trace timeline from logs/.

    Bare `logs` prints the newest run's tier-1 timeline. With a SPEC the runs
    come from that chapter's own index, newest first.

    `--html` short-circuits all of that: the dashboard is a whole-project
    artifact assembled from every bucket, so it must not be gated on whether
    THIS invocation's event stream happens to be non-empty. Handled before the
    selection and the "no events" bail below, both of which read only the
    orchestration tier -- a project whose retention has emptied that tier would
    otherwise exit 1 having written nothing.
    """
    cfg = _load_config(project_dir)
    if args.html:
        path = dashboard.write_dashboard(project_dir)
        if args.json:
            return 0 if path is not None else 1
        if path is not None:
            print(f"[ok] html: {path}")
        return 0 if path is not None else 1

    last = int(args.last)
    if last < 1:
        raise CliError("--last must be a positive integer")

    available = _known_run_ids(project_dir)
    if args.list:
        if not available:
            _fail("no logs found for this project")
            return 1
        if args.json:
            for entry in available:
                print(json.dumps(entry, ensure_ascii=False))
        else:
            for entry in available:
                print(f"{entry['run_id']}  {entry['command'] or '-':<12} "
                      f"{entry['started'] or '-':<32} "
                      f"{entry['chapters']} chapter(s)")
        if not args.json:
            print(f"[ok] {len(available)} run(s)")
        return 0
    if args.run is not None:
        chosen = _select_run(available, args.run)
        run_ids = [chosen["run_id"]]
        stems: list[str] = []
    elif args.spec:
        manifest = _load_manifest(project_dir)
        stems = [Path(f).stem for f in util.parse_range(args.spec, manifest)]
        run_ids = _chapter_run_ids(project_dir, stems)[:last]
    else:
        stems = []
        run_ids = [e["run_id"] for e in available][:last]

    if not run_ids:
        if args.spec:
            _fail(f"no logs for spec: {args.spec} (valid chapters: "
                  f"{_chapter_range(stems)})")
        else:
            _fail("no logs found for this project")
        return 1

    events = _collect_events(project_dir, stems, run_ids)
    if not events:
        _fail(f"no logs for spec: {args.spec} (valid chapters: "
              f"{_chapter_range(stems)})")
        return 1

    include_io = (args.io if args.io is not None
                  else bool(cfg.get("log_prompt_bodies", True)))
    written = ([report.write_full_report(project_dir, stem, io=include_io)
                for stem in stems] if args.report else [])

    if args.json:
        for event in events:
            print(json.dumps(_printable(event, include_io), ensure_ascii=False))
    elif stems:
        for stem in stems:
            print(f"# {stem}")
            for event in events:
                if event.get("chapter") not in (stem, f"{stem}.md"):
                    continue
                print(_describe(event, include_io))
    else:
        for event in events:
            print(_describe(event, include_io))
    for path in written:
        if path is not None and not args.json:
            print(f"[ok] report: {path}")
    if args.json:
        return 0
    print(f"[ok] {len(run_ids)} run(s), {len(events)} event(s)")
    return 0


def _chapter_range(stems: list[str]) -> str:
    numbers = sorted(int(s.split("_")[1]) for s in stems if "_" in s)
    return f"{numbers[0]}-{numbers[-1]}" if numbers else "(none)"


def _collect_events(project_dir: Path, stems: list[str],
                    run_ids: list[str]) -> list[dict]:
    """Timeline rows for the requested chapters across the requested runs,
    newest file first, preserving the order within each file."""
    wanted = set(run_ids)
    paths: list[Path] = []
    for stem in stems or [None]:
        directory = logger.bucket_dir(project_dir, stem)
        for path in sorted(directory.glob("run-*.jsonl"), reverse=True):
            if path.name[len("run-"):-len(".jsonl")] in wanted:
                paths.append(path)
    if not stems:
        for path in sorted((project_dir / "logs").glob("run-*.jsonl"),
                           reverse=True):
            if path.name[len("run-"):-len(".jsonl")] in wanted:
                paths.append(path)
    events: list[dict] = []
    for path in paths:
        events.extend(_log_jsonl(path))
    return events


def _printable(event: dict, include_io: bool) -> dict:
    if include_io or event.get("event") not in ("llm_request", "llm_retry",
                                                "llm_response"):
        return event
    return {k: v for k, v in event.items() if k not in ("prompt", "response")}


def _describe(event: dict, include_io: bool) -> str:
    name = event.get("event", "?")
    chapter = event.get("chapter")
    prefix = f"{chapter} " if chapter else ""
    bits = [f"{prefix}{name}"]
    for key in ("stage", "phase", "outcome", "verdict", "job",
                "model", "finish_reason", "elapsed_s", "calls", "attempts",
                "attempt", "kind", "backoff_s", "error"):
        if key in event and event[key] is not None:
            bits.append(f"{key}={event[key]}")
    if include_io:
        for key in ("prompt", "response"):
            if isinstance(event.get(key), str):
                bits.append(f"{key}={event[key][:200]}")
    return "  ".join(bits)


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
    except pipeline.PipelineError as exc:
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
