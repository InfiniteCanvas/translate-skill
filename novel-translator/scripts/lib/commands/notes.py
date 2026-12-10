"""Translator's-note and recap commands: tn (re-check notes) and recap
(regenerate rolling recaps)."""

from __future__ import annotations

import argparse
from pathlib import Path

from lib import project
from lib.commands import support
from lib.llm import errors as llm_errors
from lib.logs import logger
from lib.notes import recheck as tn_recheck
from lib.pipeline import util
from lib.story import recap as story


def cmd_tn(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = support._load_config(project_dir)
    manifest = support._load_manifest(project_dir)
    files = util.parse_range(args.chapters, manifest)
    support._run_start(project_dir, cfg, manifest, "tn",
               dry_run=bool(args.dry_run), chapters=len(files))
    result = tn_recheck.recheck_chapters(
        project_dir, manifest, files, cfg, dry_run=bool(args.dry_run)
    )
    logger.log_event(project_dir, {"event": "tn_recheck", **result})
    support._run_end(project_dir, "tn", "completed")
    prefix = "[dry-run] " if args.dry_run else ""
    print(
        f"{prefix}[ok] tn re-check: {result['scanned']} chapter(s) scanned, "
        f"{result['changed']} changed, "
        f"{result['notes_before']} -> {result['notes_after']} note(s)"
    )
    if not args.dry_run and not args.no_build:
        support._maybe_autobuild(project_dir, cfg, "tn", result["changed"] > 0)
    if result["failed"]:
        support._fail(f"tn re-check: could not re-evaluate: {', '.join(result['failed'])}")
        return 1
    if result["scanned"] == 0:
        support._fail("tn re-check: no eligible translated chapters in range")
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
    cfg = support._load_config(project_dir)
    manifest = support._load_manifest(project_dir)
    files = util.parse_range(args.chapters, manifest)
    support._run_start(project_dir, cfg, manifest, "recap", chapters=len(files))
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
            support._run_end(project_dir, "recap", "failed")
            raise
        except Exception as exc:
            print(f"[recap] {file}: [warn] failed: {type(exc).__name__}: {exc}")
            failed.append(file)
            continue
        print(f"[recap] {file}: regenerated ({len(recap.split())} words)")
        done.append(file)
    support._run_end(project_dir, "recap", "completed",
             {"regenerated": done, "skipped": skipped, "failed": failed})
    print(f"[ok] recap: {len(done)} regenerated, {len(skipped)} skipped, "
          f"{len(failed)} failed")
    if failed:
        support._fail("recap: failed for " + ", ".join(failed))
        return 1
    if not done:
        support._fail("recap: no eligible translated chapters in range")
        return 1
    return 0
