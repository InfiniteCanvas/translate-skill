"""The staged chapter run: run_chapter's lifecycle wrapper, the
_run_chapter stage loop (control flow only -- the stage bodies live in
stages.py and the shared run state in context.py), run_range batching and
the refusal-rate stop. Glossary growth, cleanup and over-bind remediation
live in growth.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from lib import characters, config, project, vcs
from lib.ebook import autobuild
from lib.glossary import store as glossary
from lib.llm import errors as llm_errors
from lib.logs import logger
from lib.errors import PipelineError
from lib.pipeline import chunking, context, events, growth, patching, stages, util
from lib.pipeline import state as state_mod


STAGES = (
    "TRANSLATE",
    "VALIDATE",
    "BALANCE",
    "FAITH",
    "PATCH",
    "GLOSSARY_EXPAND",
    "CHARACTER_UPDATE",
    "TN_GENERATE",
    "TN_DEDUP",
    "ASSEMBLE",
)


_STAGE_IDX = {name: i for i, name in enumerate(STAGES)}


_REFUSAL_FLOOR = 3



def _check_refusal_rate(cfg: dict, file: str, refusals: list[dict],
                        paragraphs: int) -> None:
    """Stop the run when the speech check is firing on everything.

    The refusal tier is calibrated on a real book, and it is meant to be
    rare. A check that fires on most of a chapter is not finding defects
    - it is misfiring, or the translator was never told the structure it
    has to reproduce. Either way, re-translating the book would burn the
    quota and deliver nothing, so the run stops here with the reason.

    Raises PipelineError, which aborts the range: the chapter's state is
    saved, so the run resumes where it stopped once the cause is fixed.
    """
    try:
        bound = float(util._cfg_value(cfg, "refusal_rate_bound"))
    except (TypeError, ValueError):
        bound = 0.05
    if bound <= 0:
        return
    limit = max(_REFUSAL_FLOOR, int(bound * max(1, paragraphs)))
    if len(refusals) <= limit:
        return
    rate = len(refusals) / max(1, paragraphs)
    raise PipelineError(
        f"{file}: the speech check refused {len(refusals)} of {paragraphs} "
        f"paragraph(s) ({rate:.1%}), above the bound of {bound:.1%} - the run "
        f"stops here instead of re-translating the book. Check that the "
        f"translation template carries the {{speech_section}} block (a "
        f"template that overrides it leaves the translator untold), or loosen "
        f"'refusal_rate_bound'."
    )


def run_chapter(project_dir: Path, file: str, cfg: dict, force: bool = False,
                verify_on_faith: bool = True) -> str:
    """Run the staged pipeline for one chapter.

    Returns "translated", "needs-review", or "skipped". Prints progress lines
    prefixed with "[CHAPTER_NNNN] ".

    The lifecycle wrapper: it resolves the manifest entry, takes the skip
    decision, opens chapter_start, and closes chapter_end on every exit path
    including a raise (outcome "crashed"), so a chapter never leaves an
    unclosed index line behind."""
    paths = project.paths(project_dir)
    manifest = project.load_manifest(project_dir)
    entry = project.find_entry(manifest, file)
    if entry is None:
        raise PipelineError(f"{file}: no manifest entry (run 'init' or 'status' first)")
    tag = f"[CHAPTER_{int(entry['number']):04d}]"

    if entry.get("status") == "translated" and not force:
        print(f"{tag} [ok] already translated - skipped")
        return "skipped"

    logger.index_line(project_dir, file, "open", command="translate",
                      file=file, number=int(entry.get("number", 0)))
    logger.note_chapter_start(project_dir, file)
    try:
        outcome, state, stages_run, attempts_run = _run_chapter(
            project_dir, file, cfg, force, paths, manifest, entry, tag,
            verify_on_faith)
    except Exception as exc:
        events._log_chapter_end(project_dir, file, entry, "crashed", {}, [], 0, exc)
        raise
    events._log_chapter_end(project_dir, file, entry, outcome, state, stages_run,
                     attempts_run)
    return outcome


def _run_chapter(project_dir: Path, file: str, cfg: dict, force: bool,
                 paths: dict, manifest: list[dict], entry: dict,
                 tag: str,
                 verify_on_faith: bool = True) -> tuple[str, dict, list[str], int]:
    """The staged pipeline proper. Returns (outcome, state, stages_run,
    attempts_run) so the lifecycle wrapper can report them; run_chapter owns
    the logging. The loop control flow is preserved verbatim; stage bodies
    are stages.py functions over the ChapterRun object."""
    run = context.ChapterRun(project_dir, file, cfg, force, paths, manifest,
                             entry, tag, verify_on_faith)
    early = run.prepare()
    if early is not None:
        return early, run.state, run.stages_run, run.attempts_run
    run.count_attempt = True
    while True:
        if run.count_attempt:
            run.attempts_run += 1
        run.count_attempt = True
        run.pairs = glossary.contextual(run.g, run.body_for_counts, int(util._cfg_value(run.cfg, "contextual_glossary_cap")))
        run.glossary_str = glossary.render_contextual(run.pairs)
        try:
            char_cap = int(util._cfg_value(run.cfg, "contextual_characters_cap"))
        except Exception:
            char_cap = int(config.DEFAULTS["contextual_characters_cap"])
        run.char_pairs = (characters.contextual(run.char_data, run.body_for_counts, char_cap)
                      if run.characters_enabled else [])
        run.char_section = characters.render_section(run.char_pairs)
        run.failed_stage: str | None = None
        run.patch_escalated = False
        run.start_idx = _STAGE_IDX.get(run.state["stage"], _STAGE_IDX["TRANSLATE"])

        if run.start_idx <= _STAGE_IDX["TRANSLATE"]:
            stages.translate(run)

        run.lines: list[str] = []
        run.balance_signals: list[str] = []
        run.pending_cleanup: dict | None = None
        if run.failed_stage is None:
            run.lines = list(run.state["lines"] or [])

        if run.failed_stage is None and run.start_idx <= _STAGE_IDX["VALIDATE"]:
            stages.validate(run)

        if run.failed_stage is None and run.start_idx <= _STAGE_IDX["BALANCE"]:
            stages.balance(run)

        run.investigation = None
        run.faith_rejected = False
        run.faith_errored = False
        run.faith_verdict: Any = None
        run.feedback_mark = len(run.state["feedback"])
        if run.failed_stage is None and run.start_idx <= _STAGE_IDX["FAITH"]:
            stages.faith(run)
            if run.faith_rejected:
                retired = growth._handle_overbind(run.project_dir, run.cfg, run.state, run.file, run.tag,
                                           run.investigation, run.max_attempts)
                if retired:
                    run.g = glossary.load(run.project_dir)
                contested = growth._contested_term(run.state.get("term_declines") or [])
                if contested is not None and contested not in retired:
                    entry = glossary.find(run.g, contested)
                    pinned = str((entry or {}).get("translation") or "?")
                    diagnosis = (
                        f"glossary pin contested: '{contested}' -> '{pinned}' - "
                        "the review demanded the canonical rendering, failed "
                        "the attempt that rendered it, and failed the attempt "
                        "that declined it again; no retranslation can satisfy "
                        "both. Adjudicate the glossary entry, then re-run the "
                        "chapter.")
                    run.state["feedback"].append(diagnosis)
                    logger.log_event(run.project_dir, {
                        "event": "term_whipsaw", "chapter": run.file,
                        "term": contested, "pinned": pinned,
                        "decline_history": list(run.state["term_declines"])})
                    if run.patch_round() > 0:
                        run.log_escalation("whipsaw")
                    run.state.pop("glossary_fix_retry", None)
                    state_mod.save_state(run.paths["draft"], run.file, run.state)
                    print(f"{run.tag} [FAIL] FAITH failed "
                          f"(attempt {int(run.state['attempt']) + 1}/{run.max_attempts})")
                    for item in run.state["feedback"]:
                        print(f"{run.tag} [FAIL] feedback: {item}")
                    print(f"{run.tag} [FAIL] {diagnosis}")
                    print(f"{run.tag} [FAIL] stopped retranslation - marked needs-review")
                    project.set_status(run.manifest, run.file, "needs-review")
                    project.save_manifest(run.project_dir, run.manifest)
                    return "needs-review", run.state, run.stages_run, run.attempts_run
                try:
                    targets = patching._select_patch_targets(run.faith_verdict, run.source_lines, run.cfg,
                                                    run.investigation, run.patch_round())
                except PipelineError:
                    raise
                except Exception:
                    targets = None
                if targets is not None:
                    verdict_issues = run.faith_verdict.get("issues") or []
                    run.state["patch"] = {
                        "targets": targets,
                        "issues": [
                            {"line": item.get("line"),
                             "severity": patching._norm_label(item.get("severity")),
                             "category": patching._norm_label(item.get("category")),
                             "reason": item.get("reason")}
                            for item in verdict_issues
                            if isinstance(item, dict)
                            and not isinstance(item.get("line"), bool)
                            and item.get("line") in targets
                        ],
                        "feedback_mark": run.feedback_mark,
                    }
                    run.state["stage"] = "PATCH"
                    state_mod.save_state(run.paths["draft"], run.file, run.state)
                    run.count_attempt = False
                    continue

        if run.failed_stage is None and run.start_idx == _STAGE_IDX["PATCH"] and (
                not run.faith_anchored or chunking._patching_disabled(run.cfg)
                or run.patch_round() >= int(util._cfg_value(run.cfg, "patch_max_attempts"))):
            run.log_escalation("disabled")
            run.state.pop("patch", None)
            run.failed_stage = "FAITH"
            run.patch_escalated = True

        if run.failed_stage is None and run.start_idx == _STAGE_IDX["PATCH"]:
            stages.patch(run)
            if run.escalation is None and run.patched is not None:
                project.write_chapter(
                    run.paths["draft"] / f"{run.stem}.md",
                    {**run.fm, "title": run.state["title"]}, "\n".join(run.patched))
                (run.paths["draft"] / f"{run.stem}.lines.json").write_text(
                    json.dumps({"title": run.state["title"], "lines": run.patched},
                               ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n",
                )
                run.state["lines"] = run.patched
                run.state["patch_attempts"] = run.patch_index
                run.state["patch_feedback_mark"] = int(run.job["feedback_mark"])
                run.state.pop("patch", None)
                run.state["stage"] = "VALIDATE"
                state_mod.save_state(run.paths["draft"], run.file, run.state)
                non_empty = sum(1 for line in run.source_lines if line.strip())
                logger.log_event(run.project_dir, {
                    "event": "patch_applied", "chapter": run.file,
                    "attempt": int(run.state["attempt"]) + 1,
                    "patch": run.patch_index,
                    "target_lines": list(run.targets),
                    "fraction": round(len(run.targets) / max(1, non_empty), 4)})
                print(f"{run.tag} [ok] patch {run.patch_index}/{run.patch_budget} applied to "
                      f"{len(run.targets)} line(s) - re-verifying")
                run.count_attempt = False
                continue
            run.log_escalation(run.escalation or "error", run.escalation_detail)
            run.state.pop("patch", None)
            run.failed_stage = "FAITH"
            run.patch_escalated = True

        if run.failed_stage is None and run.start_idx <= _STAGE_IDX["GLOSSARY_EXPAND"]:
            stages.glossary_expand(run)

        if (run.failed_stage is None and run.start_idx <= _STAGE_IDX["CHARACTER_UPDATE"]
                and run.characters_enabled):
            stages.character_update(run)

        if run.failed_stage is None and run.start_idx <= _STAGE_IDX["TN_GENERATE"]:
            stages.tn_generate(run)

        if run.failed_stage is None and run.start_idx <= _STAGE_IDX["TN_DEDUP"]:
            stages.tn_dedup(run)

        if run.failed_stage is None:
            stages.assemble(run)
            return "translated", run.state, run.stages_run, run.attempts_run

        assert run.failed_stage is not None
        if not run.patch_escalated and run.patch_round() > 0:
            if run.failed_stage == "VALIDATE":
                run.log_escalation("validate")
            elif run.faith_errored:
                run.log_escalation("faith_error")
            elif not run.faith_anchored or chunking._patching_disabled(run.cfg):
                run.log_escalation("disabled")
            elif run.patch_round() >= int(util._cfg_value(run.cfg, "patch_max_attempts")):
                run.log_escalation("exhausted")
            else:
                run.log_escalation("untargetable")
        run.state["patch_attempts"] = 0
        run.state.pop("patch", None)
        run.state.pop("patch_feedback_mark", None)
        run.state["attempt"] = int(run.state["attempt"]) + 1
        run.state["stage"] = "TRANSLATE"
        if run.failed_stage != "TRANSLATE":
            run.state["chunks"] = []
        if run.lines:
            run.state["rejected"] = list(run.lines)
        state_mod.save_state(run.paths["draft"], run.file, run.state)
        run.log_feedback(run.failed_stage)
        logger.log_event(run.project_dir, {"event": "attempt_failed", "chapter": run.file,
                                    "attempt": run.state["attempt"], "stage": run.failed_stage,
                                    "feedback": list(run.state["feedback"][-3:])})
        print(f"{run.tag} [FAIL] {run.failed_stage} failed (attempt {run.state['attempt']}/{run.max_attempts})")
        if run.state.pop("glossary_fix_retry", False):
            run.state["glossary_fix_retries"] = int(run.state.get("glossary_fix_retries", 0)) + 1
            state_mod.save_state(run.paths["draft"], run.file, run.state)
            print(f"{run.tag} [init] glossary auto-fix landed on the final attempt "
                  "- retrying once with the corrected glossary")
        elif int(run.state["attempt"]) >= run.max_attempts:
            project.set_status(run.manifest, run.file, "needs-review")
            project.save_manifest(run.project_dir, run.manifest)
            for item in run.state["feedback"]:
                print(f"{run.tag} [FAIL] feedback: {item}")
            print(f"{run.tag} [FAIL] gave up after {run.state['attempt']} attempts - marked needs-review")
            return "needs-review", run.state, run.stages_run, run.attempts_run


def _chapter_subject(file: str, outcome: str) -> str:
    """Commit subject for one finished chapter; the number comes from the
    CHAPTER_NNNN filename (manifest order would re-read chapters.json)."""
    match = project.CHAPTER_RE.match(file)
    number = int(match.group(1)) if match else 0
    return f"translate: chapter {number:04d} ({outcome})"


def run_range(project_dir: Path, files: list[str], cfg: dict, force: bool = False,
              verify_on_faith: bool = True,
              prepare: Callable[[str], None] | None = None) -> dict:
    """Run run_chapter sequentially over files.

    Returns {"translated": [...], "needs-review": [...], "skipped": [...]}.
    A chapter whose run raises (e.g. ValueError from malformed YAML frontmatter
    in its source file) is reported, marked needs-review, and skipped so the
    remaining chapters still run. KeyboardInterrupt always propagates (it
    derives from BaseException, not Exception). When auto_build_epub is
    enabled, a serialized background epub build runs after each translated
    chapter and finalize() guarantees a complete final epub.

    `prepare`, when given, runs for each chapter immediately BEFORE its
    run_chapter. `retry` uses it to clear that chapter's artifacts just in
    time: a provider failure (or Ctrl-C) that aborts the batch must leave the
    chapters it never reached untouched, instead of erasing every selected
    chapter's state up front. (A PipelineError raised by run_chapter
    deliberately aborts the whole range; that is what makes abort-and-resume
    possible.)
    """
    scheduler = (
        autobuild.AutoBuildScheduler(project_dir)
        if files and util._cfg_value(cfg, "auto_build_epub") else None
    )
    results: dict[str, list[str]] = {"translated": [], "needs-review": [], "skipped": []}
    try:
        for file in files:
            try:
                if prepare is not None:
                    prepare(file)
                outcome = run_chapter(project_dir, file, cfg, force=force,
                                     verify_on_faith=verify_on_faith)
            except (PipelineError, llm_errors.LLMFatal):
                raise
            except Exception as exc:
                reason = str(exc).strip() or type(exc).__name__
                print(f"[FAIL] {file}: {reason.splitlines()[0]}")
                try:
                    manifest = project.load_manifest(project_dir)
                    project.set_status(manifest, file, "needs-review")
                    project.save_manifest(project_dir, manifest)
                except Exception:
                    print(f"[FAIL] {file}: could not mark needs-review in the manifest")
                results.setdefault("needs-review", []).append(file)
                vcs.commit(project_dir, _chapter_subject(file, "needs-review"))
                continue
            results.setdefault(outcome, []).append(file)
            if outcome != "skipped":
                vcs.commit(project_dir, _chapter_subject(file, outcome))
            if outcome == "translated" and scheduler is not None:
                scheduler.trigger(file)
                scheduler.poll()
    except KeyboardInterrupt:
        if scheduler is not None:
            scheduler.abort()
        raise
    if scheduler is not None:
        scheduler.finalize()
    return results
