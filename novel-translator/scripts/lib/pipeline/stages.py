"""The per-stage bodies of _run_chapter, extracted verbatim: each function
runs one stage from stage_enter through stage_exit, reading and writing the
cross-stage state on the ChapterRun object. The heterogeneous guards, the
post-FAITH and post-PATCH control flow, the two count_attempt=False restarts
and the failure tail stay in chapter.py's loop.
"""

from __future__ import annotations

import json

from lib import characters, config, project
from lib.ebook import assemble as assemble_mod
from lib.errors import PipelineError
from lib.glossary import balance as balance_mod, store as glossary
from lib.llm import errors as llm_errors, extract as llm_extract
from lib.logs import logger
from lib.notes import tn
from lib.review import findings
from lib.story import recap as story
from lib.pipeline import chat, chunking, events, growth, patching, schemas, templates, util
from lib.pipeline import state as state_mod
from lib.pipeline.context import ChapterRun


def translate(run: ChapterRun) -> None:
    """The TRANSLATE body: deterministic chunk packing, per-chunk
    persistence and corrective retry, writing the draft and lines."""
    _t0 = run.stage_enter("TRANSLATE")
    try:
        logger.log_event(run.project_dir, {"event": "attempt", "chapter": run.file,
                            "attempt": run.state["attempt"] + 1})
        max_out = int(util._cfg_value(run.cfg, "translate_max_output_tokens"))
        translator_blocks = config.provider_list(run.cfg, "translator")
        provider_max = min(
            config.block_cap(b) for b in translator_blocks
        )
        chunking._check_translator_caps(translator_blocks, wire_cap=max_out)
        pack_cap = min(max_out, provider_max)
        chunking._note_token_cap(provider_max, max_out, pack_cap)
        escalated = chunking._escalated_cap(pack_cap, provider_max, max_out)
        plan = chunking._pack_chunks(run.source_lines, pack_cap, escalated,
                            max_out)
        n_chunks = len(plan)
        src_total = len(run.source_lines)
        completed = [c for c in (run.state.get("chunks") or [])
                     if isinstance(c, list)]
        if (len(completed) > n_chunks
                or any(len(completed[i]) != plan[i][1] - plan[i][0]
                       or not all(isinstance(ln, str) for ln in completed[i])
                       for i in range(len(completed)))):
            print(f"{run.tag} [warn] saved chunks do not match the current packing "
                  "(source or config changed?) - retranslating from scratch")
            completed = []
        tlines: list[str] = [ln for c in completed for ln in c]
        title: str | None = None
        if completed:
            prev_title = run.state.get("title")
            if isinstance(prev_title, str) and prev_title:
                title = prev_title
        if 0 < len(completed) < n_chunks:
            print(f"{run.tag} [init] resuming translation at part "
                  f"{len(completed) + 1}/{n_chunks} "
                  f"({len(tlines)} lines already done)")
        for k in range(len(completed), n_chunks):
            lo, hi, call_max_tokens = plan[k]
            chunk = run.source_lines[lo:hi]
            expected = list(range(lo + 1, hi + 1))
            if n_chunks > 1:
                print(f"{run.tag} [init] translating part {k + 1}/{n_chunks} (lines {lo + 1}-{hi})")
            numbered = [{"i": lo + j + 1, "t": ln} for j, ln in enumerate(chunk)]
            if k == 0 or not tlines:
                chunk_background = templates.background_section(
                    run.novel_background, run.recap_section, run.neighbor_section,
                    run.char_section
                )
            else:
                tail = [ln for ln in tlines if ln.strip()][-2:]
                continuity = (
                    "The final lines of the previous part, already translated "
                    "(for continuity only - do NOT retranslate them):\n"
                    + "\n".join(tail)
                )
                chunk_background = templates.background_section(
                    run.novel_background, run.recap_section, run.neighbor_section,
                    continuity.strip(), run.char_section
                )
            chunk_ctx = run.build_ctx(
                [],
                feedback=templates._feedback_section(run.state["feedback"], run.state["rejected"], lo, hi),
                extra={
                    "source_lines": json.dumps(numbered, ensure_ascii=False),
                    "line_count": str(len(chunk)),
                    "background_section": chunk_background,
                    "speech_section": findings.speech_structure(chunk, lo + 1),
                    "chunk_info": (
                        f"You are translating part {k + 1} of {n_chunks} of one chapter "
                        f"(source lines {lo + 1}-{hi} of {src_total}). Other parts are "
                        "translated separately: translate ONLY the lines below - no "
                        "recap of earlier parts, no continuation into later parts."
                        if n_chunks > 1
                        else ""
                    ),
                },
            )
            prompt = templates.fill(run.tpl_translation, chunk_ctx, "translation.md")
            clines: list[str] | None = None
            for chunk_attempt in (1, 2):
                resp = chat._chat(
                    run.project_dir, run.cfg, "translator", prompt,
                    json_schema=schemas.TRANSLATION_SCHEMA,
                    max_tokens=call_max_tokens,
                    chapter=run.file,
                )
                parse_note = ""
                try:
                    data = llm_extract.extract_json(resp)
                except llm_errors.LLMError as exc:
                    data = None
                    parse_note = f" ({exc}; raw response starts: {resp[:120]!r})"
                got = data.get("lines") if isinstance(data, dict) else None
                ctitle = data.get("title") if isinstance(data, dict) else None
                problem = ""
                truncated = data is None and chunking._response_cut(resp)
                if not isinstance(ctitle, str) or not isinstance(got, list):
                    problem = (
                        "response was not a JSON object with a 'title' string and a "
                        "'lines' array" + parse_note
                    )
                elif all(isinstance(x, dict) and isinstance(x.get("i"), int)
                         and not isinstance(x.get("i"), bool)
                         and isinstance(x.get("t"), str) for x in got):
                    by_idx: dict[int, list[str]] = {}
                    for x in got:
                        by_idx.setdefault(x["i"], []).append(x["t"])
                    present = set(by_idx)
                    missing = [i for i in expected if i not in present]
                    dupes = sorted(str(i) for i, v in by_idx.items() if len(v) > 1)
                    outside = sorted(str(i) for i in present - set(expected))
                    if not missing and not dupes and not outside:
                        clines = [by_idx[i][0] for i in expected]
                    else:
                        bits = []
                        if missing:
                            truncated = True
                            bits.append("missing line(s) " + ", ".join(map(str, missing)))
                        if dupes:
                            bits.append("duplicated line index(es) " + ", ".join(dupes))
                        if outside:
                            bits.append("out-of-range index(es) " + ", ".join(outside))
                        problem = "; ".join(bits)
                elif all(isinstance(x, str) for x in got):
                    if len(got) == len(chunk):
                        clines = list(got)
                    else:
                        problem = (
                            f"expected {len(chunk)} lines, the response had {len(got)}"
                        )
                else:
                    problem = (
                        'each lines entry must be {"i": <source line number>, '
                        '"t": "<translation>"}'
                    )
                if clines is not None:
                    if title is None:
                        title = ctitle
                    break
                problem = (
                    f"part {k + 1} of {n_chunks} covers source lines {lo + 1}-{hi}: "
                    + problem
                    + '. Return exactly one {"i", "t"} object per input line, '
                    "echoing each input line's i."
                )
                if chunk_attempt == 1:
                    if truncated:
                        call_max_tokens = escalated
                    retry_ctx = dict(chunk_ctx)
                    retry_ctx["feedback_section"] = (
                        "NOTE: the previous response for this part was rejected. Fix "
                        "the issue and translate these lines again from scratch:\n- "
                        + problem
                    )
                    prompt = templates.fill(run.tpl_translation, retry_ctx, "translation.md")
                else:
                    run.log_chunk(k, n_chunks, lo, hi, call_max_tokens,
                              chunk_attempt, "failed", problem)
                    raise ValueError(f"TRANSLATE {problem}")
            run.log_chunk(k, n_chunks, lo, hi, call_max_tokens,
                      chunk_attempt, "ok")
            tlines.extend(clines)
            completed.append(clines)
            run.state["chunks"] = completed
            if title is not None:
                run.state["title"] = title
            state_mod.save_state(run.paths["draft"], run.file, run.state)
        run.state.pop("chunks", None)
        run.state["title"] = title or ""
        run.state["lines"] = tlines
        project.write_chapter(
            run.paths["draft"] / f"{run.stem}.md", {**run.fm, "title": title}, "\n".join(tlines)
        )
        (run.paths["draft"] / f"{run.stem}.lines.json").write_text(
            json.dumps({"title": title, "lines": tlines}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n",
        )
    except PipelineError:
        raise
    except Exception as exc:
        run.state["feedback"].append(f"TRANSLATE failed: {type(exc).__name__}: {exc}")
        run.failed_stage = "TRANSLATE"
    run.stage_exit("TRANSLATE", _t0)


def validate(run: ChapterRun) -> None:
    """The VALIDATE body: line-count and emptiness pairing, the speech
    gate and the refusal-rate stop."""
    from lib.pipeline import chapter
    _t0 = run.stage_enter("VALIDATE")
    run.advance("VALIDATE")
    issues: list[str] = []
    if len(run.lines) != len(run.source_lines):
        issues.append(
            f"line count mismatch: source has {len(run.source_lines)} lines "
            f"but translation has {len(run.lines)}"
        )
    else:
        for i, (src, dst) in enumerate(zip(run.source_lines, run.lines), start=1):
            if not src.strip() and dst.strip():
                issues.append(f"Line {i}: source line is empty but translation is not")
            elif src.strip() and not dst.strip():
                issues.append(f"Line {i}: translation line is empty but source is not")
        speech = findings.check_speech(run.source_lines, run.lines)
        refusals = findings.refusal_findings(speech)
        run.state["findings"] = findings.report_findings(speech)
        if refusals:
            issues.extend(
                findings.feedback_lines(refusals, run.source_lines, run.lines))
            chapter._check_refusal_rate(run.cfg, run.file, refusals, len(run.source_lines))
    if issues:
        run.state["feedback"].extend(issues)
        run.log_gate("VALIDATE", "fail", issues)
        run.failed_stage = "VALIDATE"
    run.stage_exit("VALIDATE", _t0)


def balance(run: ChapterRun) -> None:
    """The BALANCE body: the advisory drift check and the deferred
    cleanup decision."""
    _t0 = run.stage_enter("BALANCE")
    run.advance("BALANCE")
    try:
        drift_signals, warnings, over_count = balance_mod.check(
            run.pairs,
            run.lines,
            util._cfg_value(run.cfg, "min_term_coverage"),
            util._cfg_value(run.cfg, "fuzzy_max_distance"),
        )
        if drift_signals or warnings or over_count:
            logger.log_event(run.project_dir, {
                "event": "balance_advisory", "chapter": run.file,
                "drift_signals": [f["message"] for f in drift_signals],
                "warnings": warnings, "over_count": over_count,
            })
        if warnings:
            for warning in warnings[:5]:
                print(f"{run.tag} [warn] balance advisory: {warning}")
            if len(warnings) > 5:
                print(f"{run.tag} [warn] ... and {len(warnings) - 5} more (see logs)")
        if drift_signals:
            if util._cfg_value(run.cfg, "glossary_auto_cleanup"):
                drift_signals, run.pending_cleanup = growth._cleanup_drift_signals(
                    run.project_dir, run.cfg, run.tpl_glossary_cleanup,
                    drift_signals, run.body_for_counts, run.tag, chapter=run.file,
                )
            for f in drift_signals:
                print(f"{run.tag} [warn] balance drift signal: {f['message']}")
            run.balance_signals = [f["message"] for f in drift_signals]
    except PipelineError:
        raise
    except Exception as exc:
        print(f"{run.tag} [warn] balance check failed - continuing: {type(exc).__name__}: {exc}")
        logger.log_event(run.project_dir, {
            "event": "balance_advisory", "chapter": run.file,
            "error": f"{type(exc).__name__}: {exc}",
        })
    run.stage_exit("BALANCE", _t0)


def faith(run: ChapterRun) -> None:
    """The FAITH body: the faithfulness verdict, feedback accumulation,
    term-decline recording and the over-bind investigation."""
    _t0 = run.stage_enter("FAITH")
    run.advance("FAITH")
    try:
        faith_extra = {
            "balance_signals_section": run.balance_signals_section(),
            "background_section": templates.background_section(
                run.novel_background, run.recap_section, run.neighbor_section,
                run.char_section
            ),
        }
        if run.faith_anchored:
            faith_extra["source_lines"] = json.dumps(
                [{"i": n, "t": ln}
                 for n, ln in enumerate(run.source_lines, start=1)],
                ensure_ascii=False)
            faith_extra["translation_lines"] = json.dumps(
                [{"i": n, "t": ln}
                 for n, ln in enumerate(run.lines, start=1)],
                ensure_ascii=False)
        prompt = templates.fill(
            run.tpl_faithfulness,
            run.build_ctx(run.lines, extra=faith_extra),
            "faithfulness.md",
        )
        resp = chat._chat(run.project_dir, run.cfg, "reviewer", prompt,
                      json_schema=(schemas.VERDICT_SCHEMA if run.faith_anchored
                                   else schemas.LEGACY_VERDICT_SCHEMA),
                      chapter=run.file)
        data = llm_extract.extract_json(resp)
        verdict = data.get("verdict") if isinstance(data, dict) else None
        reasons = data.get("reasons") if isinstance(data, dict) else None
        issues = (data.get("issues")
                  if run.faith_anchored and isinstance(data, dict) else None)
        stale_mark = run.state.pop("patch_feedback_mark", None)
        if util._is_count(stale_mark) and stale_mark <= len(run.state["feedback"]):
            del run.state["feedback"][stale_mark:]
        if verdict != "SUCCESS":
            if run.faith_anchored:
                run.faith_verdict = data
            fb = (
                [str(r) for r in reasons if str(r).strip()]
                if isinstance(reasons, list)
                else []
            )
            if not fb and run.faith_anchored:
                fb = patching._issues_feedback(issues)
            if not fb:
                fb = ["faithfulness review rejected the translation without giving reasons"]
            run.feedback_mark = len(run.state["feedback"])
            run.state["feedback"].extend(fb)
            run.log_gate("FAITH", "fail", fb)
            if run.faith_anchored:
                run.log_result("faithfulness", verdict=verdict,
                           reasons=fb, accepted=False,
                           issues=issues if isinstance(issues, list) else [])
            else:
                run.log_result("faithfulness", verdict=verdict,
                           reasons=fb, accepted=False)
            run.failed_stage = "FAITH"
            run.faith_rejected = True
            if run.patch_round() == 0:
                growth._record_term_declines(run.project_dir, run.cfg, run.g, run.state, run.file,
                                      run.body_for_counts, run.lines, run.tag)
            run.investigation = growth._investigate_glossary_rejection(
                run.project_dir, run.cfg, run.g, run.file, run.source_lines, run.lines, run.tag,
                run.verify_on_faith)
        else:
            run.log_gate("FAITH", "pass", [])
            run.log_result("faithfulness", verdict=verdict,
                       reasons=[], accepted=True)
            if run.patch_round() > 0:
                logger.log_event(run.project_dir, {
                    "event": "patch_resolved", "chapter": run.file,
                    "attempt": int(run.state["attempt"]) + 1,
                    "patches": run.patch_round()})
    except PipelineError:
        raise
    except Exception as exc:
        run.state["feedback"].append(f"FAITH review failed: {type(exc).__name__}: {exc}")
        run.log_gate("FAITH", "error", [f"{type(exc).__name__}: {exc}"])
        run.failed_stage = "FAITH"
        run.faith_errored = True
    run.stage_exit("FAITH", _t0)


def patch(run: ChapterRun) -> None:
    """The PATCH body: the targeted re-translation call and its response
    validation, writing patched/escalation for the loop."""
    run.job = run.state["patch"]
    run.targets = sorted(set(run.job["targets"]))
    run.patch_index = run.patch_round() + 1
    run.patch_budget = int(util._cfg_value(run.cfg, "patch_max_attempts"))
    _t0 = run.stage_enter(
        "PATCH",
        f": patch {run.patch_index}/{run.patch_budget}, lines "
        + ", ".join(str(t) for t in run.targets))
    run.patched: list[str] | None = None
    run.escalation: str | None = None
    run.escalation_detail = ""
    try:
        spans = patching._build_patch_windows(
            run.source_lines, run.lines, run.targets,
            int(util._cfg_value(run.cfg, "patch_context_window")))
        window_text = "\n".join(
            "\n".join(run.source_lines[a - 1:b]) for a, b in spans)
        window_pairs = glossary.contextual(
            run.g, window_text, int(util._cfg_value(run.cfg, "contextual_glossary_cap")))
        tpl_patch = templates._load_template(run.templates_dir, "translation_patch.md")
        prompt = templates.fill(
            tpl_patch,
            run.build_ctx(
                run.lines,
                extra={
                    "glossary": glossary.render_contextual(window_pairs),
                    "background_section": templates.background_section(
                        run.novel_background, run.recap_section, run.char_section),
                    "speech_section": patching._patch_speech_section(
                        run.source_lines, run.targets),
                    "issues_block": patching._render_patch_issues(
                        run.job["issues"], run.targets),
                    "windows_block": patching._render_patch_windows(
                        run.source_lines, run.lines, run.targets, spans),
                },
            ),
            "translation_patch.md",
        )
        resp = chat._chat(
            run.project_dir, run.cfg, "translator", prompt,
            json_schema=schemas.PATCH_SCHEMA,
            max_tokens=chunking._patch_max_tokens(run.cfg),
            chapter=run.file, arbitration="patch")
        run.patched, run.escalation, run.escalation_detail = patching._check_patch_response(
            resp, run.source_lines, run.lines, run.targets)
    except PipelineError:
        raise
    except Exception as exc:
        run.patched = None
        run.escalation = "error"
        run.escalation_detail = f"{type(exc).__name__}: {exc}"
    run.stage_exit("PATCH", _t0)


def glossary_expand(run: ChapterRun) -> None:
    """The GLOSSARY_EXPAND body: deferred cleanup application and one
    expansion call, diff-saved onto the live glossary."""
    _t0 = run.stage_enter("GLOSSARY_EXPAND")
    run.advance("GLOSSARY_EXPAND")
    if run.pending_cleanup is not None:
        if growth._apply_pending_cleanup(run.project_dir, run.pending_cleanup, run.file, run.tag):
            run.g = glossary.load(run.project_dir)
        run.pending_cleanup = None
    before = growth._glossary_terms_snapshot(run.g)
    try:
        growth.expand_glossary_terms(
            run.project_dir, run.cfg, run.file, run.chapter_order, run.tag, run.g,
            run.tpl_glossary_expand, run.tpl_glossary_merge, run.build_ctx(run.lines),
            log_result=run.log_result)
    except PipelineError:
        raise
    except Exception as exc:
        print(f"{run.tag} [warn] glossary expansion failed: {type(exc).__name__}: {exc}")
    finally:
        growth._save_glossary_changes(run.project_dir, run.g, before)
    run.stage_exit("GLOSSARY_EXPAND", _t0)


def character_update(run: ChapterRun) -> None:
    """The CHARACTER_UPDATE body: one advisory extraction merged into
    the character sheet and diff-saved."""
    _t0 = run.stage_enter("CHARACTER_UPDATE")
    run.advance("CHARACTER_UPDATE")
    if run.char_reason is not None and not run.char_data.get("characters"):
        print(f"{run.tag} [warn] skipped character update: {run.char_reason}")
    else:
        if run.char_reason is not None:
            print(f"{run.tag} [warn] {run.char_reason}")
        before_chars = characters.snapshot(run.char_data)
        modified: set[str] = set()
        flush_reasons: list[str] = []
        try:
            tpl_character_extract = templates._load_template(run.templates_dir, "character_extract.md")
            max_updates = int(util._cfg_value(run.cfg, "max_character_updates"))
            prompt = templates.fill(
                tpl_character_extract,
                {**run.build_ctx(run.lines, extra={"known_characters": characters.render_known(run.char_pairs)}),
                 "max_character_updates": str(max_updates)},
                "character_extract.md",
            )
            resp = chat._chat(run.project_dir, run.cfg, "characters", prompt,
                         json_schema=schemas.CHARACTER_UPDATE_SCHEMA,
                         chapter=run.file, arbitration="characters")
            resp_data = llm_extract.extract_json(resp)
            updates = resp_data.get("updates") if isinstance(resp_data, dict) else None
            if not isinstance(updates, list):
                raise ValueError("expected an 'updates' array")
            run.char_data, modified, skipped = characters.apply_updates(
                run.char_data, updates, run.file, run.g, max_updates=max_updates)
            for reason in skipped:
                print(f"{run.tag} [warn] skipped character update: {reason}")
            run.log_result("character_update", proposed=len(updates),
                       applied=sorted(modified), skipped=skipped)
        except llm_errors.LLMFatal:
            raise
        except Exception as exc:
            print(f"{run.tag} [warn] character extraction failed - continuing: "
                  f"{type(exc).__name__}: {exc}")
        finally:
            try:
                flush_reasons = characters.save_diff(
                    run.project_dir, run.char_data, before_chars, modified)
            except Exception as exc:
                flush_reasons = [
                    f"characters.json could not be written "
                    f"({type(exc).__name__}: {exc}) - wrote nothing"]
            for reason in flush_reasons:
                print(f"{run.tag} [warn] {reason}")
        written = set() if any("wrote nothing" in r for r in flush_reasons) else {
            s for s in modified
            if not any(r in (f"characters: kept your edit to {s}",
                             f"characters: kept your deletion of {s}",
                             f"characters: {s} is no longer in the sheet - skipped")
                       for r in flush_reasons)}
        if written:
            print(f"{run.tag} [ok] characters: {len(written)} updated "
                  f"({', '.join(sorted(written))})")
    run.stage_exit("CHARACTER_UPDATE", _t0)


def tn_generate(run: ChapterRun) -> None:
    """The TN_GENERATE body: one annotator call for translator notes."""
    _t0 = run.stage_enter("TN_GENERATE")
    run.advance("TN_GENERATE")
    try:
        max_notes = int(util._cfg_value(run.cfg, "max_notes_per_chapter"))
        prompt = templates.fill(
            run.tpl_tn_generate,
            run.build_ctx(run.lines, extra={"max_notes": str(max_notes)}),
            "tn_generate.md",
        )
        resp = chat._chat(run.project_dir, run.cfg, "annotator", prompt,
                      json_schema=schemas.NOTES_SCHEMA, chapter=run.file)
        data = llm_extract.extract_json(resp)
        raw_notes = data.get("notes") if isinstance(data, dict) else None
        if not isinstance(raw_notes, list):
            raise ValueError("expected a 'notes' array")
        run.state["notes"] = raw_notes
        run.log_result("tn_generate", notes_returned=len(raw_notes))
    except PipelineError:
        raise
    except Exception as exc:
        print(f"{run.tag} [warn] note generation failed - continuing without notes: {exc}")
        run.state["notes"] = []
    run.stage_exit("TN_GENERATE", _t0)


def tn_dedup(run: ChapterRun) -> None:
    """The TN_DEDUP body: note dedup against history, drops and the
    console summary."""
    _t0 = run.stage_enter("TN_DEDUP")
    run.advance("TN_DEDUP")
    kept_notes, history, warnings, dropped = tn.process(
        run.state["notes"] or [],
        len(run.lines),
        run.chapter_order,
        tn.load_history(run.project_dir),
        int(util._cfg_value(run.cfg, "tn_gap_chapters")),
        bool(util._cfg_value(run.cfg, "tn_keep_low_confidence")),
        max_notes=int(util._cfg_value(run.cfg, "max_notes_per_chapter")),
    )
    tn.save_history(run.project_dir, history)
    run.state["notes"] = kept_notes
    for warning in warnings:
        print(f"{run.tag} [warn] {warning}")
    tn.save_dropped(run.project_dir, run.file, dropped)
    print(events._notes_report_line(run.tag, run.stem, kept_notes, dropped))
    run.log_result("tn_dedup", notes_returned=len(run.state["notes"] or []),
               kept=len(kept_notes), dropped=len(dropped))
    run.stage_exit("TN_DEDUP", _t0)


def assemble(run: ChapterRun) -> None:
    """The ASSEMBLE body: write the translated chapter, notes and
    findings, close the draft state and record the recap."""
    _t0 = run.stage_enter("ASSEMBLE")
    run.advance("ASSEMBLE")
    out_path = run.paths["translated"] / run.file
    assemble_mod.assemble(out_path, run.fm, run.state["title"] or "", list(run.lines))
    tn.save_notes(run.project_dir, run.file, list(run.lines), list(run.state["notes"] or []))
    try:
        findings.write_findings(
            run.project_dir, run.file, list(run.state.get("findings") or []),
            run.source_lines, list(run.lines))
    except OSError as exc:
        print(f"{run.tag} [warn] could not write the findings record: {exc}")
    (run.paths["draft"] / f"{run.stem}.state.json").unlink(missing_ok=True)
    project.set_status(run.manifest, run.file, "translated")
    try:
        project.save_manifest(run.project_dir, run.manifest)
    except OSError as exc:
        print(f"[warn] manifest update failed for {run.file}: {exc} - "
              "chapter file is written; status stays in-progress")
    print(
        f"{run.tag} [ok] translated -> {out_path.name} "
        f"(title: {run.state['title']}, notes: {len(run.state['notes'] or [])})"
    )
    story.record_recap(run.project_dir, run.cfg, run.file,
                       run.state["title"] or "", "\n".join(run.lines),
                       run.prev_recap, run.tag)
    run.stage_exit("ASSEMBLE", _t0)
