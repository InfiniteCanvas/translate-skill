"""The staged chapter run: run_chapter's lifecycle wrapper, the
_run_chapter stage loop, run_range batching, the refusal-rate stop, and the
glossary growth, cleanup and overbind-remediation helpers.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from lib import characters, config, project, vcs
from lib.ebook import assemble, autobuild
from lib.glossary import balance, store as glossary
from lib.notes import tn
from lib.review import findings
from lib.story import recap as story, styles
from lib.llm import errors as llm_errors, extract as llm_extract
from lib.logs import logger
from lib.errors import PipelineError
from lib.pipeline import chat, chunking, events, patching, schemas, templates, util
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



def _apply_glossary_proposal(
    g: dict, proposal: Any, chapter_order: int, cfg: dict, merge_template: str,
    tag: str, project_dir: Path,
    corpus: str = "", min_occurrences: int = 0,
    chapter: str | None = None,
) -> None:
    """Apply one glossary proposal: add, merge, absorb, or silently skip.

    Every proposal whose source does not match an existing entry -- nickname
    absorption included -- is gated on novel-wide significance: when
    min_occurrences > 0 it is added (or absorbed as a variant) only if the
    term occurs at least that many times in `corpus`. The source of a
    matched entry is never re-gated and real merges of a matched entry stay
    ungated, but any NEW variant a re-proposal carries is gated like a
    brand-new term (same corpus, same threshold), so a one-occurrence
    string can never become a permanently matchable variant through the
    back door. Raises on malformed proposals or merge failures; callers
    treat those as non-fatal and skip the proposal.
    """
    if not isinstance(proposal, dict):
        raise ValueError(f"proposal is {type(proposal).__name__}, expected an object")
    src = proposal.get("source")
    tr = proposal.get("translation")
    df = proposal.get("definition")
    cat = proposal.get("category")
    for value in (src, tr, df, cat):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("proposal fields source/translation/definition/category must be non-empty strings")
    ctx_text = proposal.get("context")
    context = ctx_text.strip() if isinstance(ctx_text, str) else ""
    raw_variants = proposal.get("variants")
    variants = (
        [v.strip() for v in raw_variants if isinstance(v, str) and v.strip()]
        if isinstance(raw_variants, list)
        else []
    )
    if src in glossary.retired_sources(g):
        print(f"{tag} [glossary] skip re-adding retired term '{src}'")
        return

    def union_variants(entry: dict, add: list[str]) -> None:
        current = [v for v in (entry.get("variants") or []) if isinstance(v, str) and v]
        new = [
            v for v in add
            if v not in current and v != str(entry.get("source", ""))
        ]
        if new:
            entry["variants"] = current + new
            print(f"{tag} [ok] glossary ~ '{entry.get('source', '')}' +variant(s) {', '.join(new)}")

    existing = glossary.find(g, src)
    if existing is None:
        if min_occurrences > 0:
            seen = glossary.count_in_text({"source": src, "variants": variants}, corpus)
            if seen < min_occurrences:
                print(f"{tag} [glossary] skip '{src}' - {seen} occurrence(s) across the novel (min {min_occurrences})")
                return
        for term in g.get("terms", []):
            esrc = str(term.get("source", ""))
            etr = str(term.get("translation", "")).strip().lower()
            if etr == tr.strip().lower() and esrc and (src in esrc or esrc in src):
                union_variants(term, [src] + variants)
                return
        if cat not in glossary.CATEGORIES:
            print(f"{tag} [glossary] warn unknown category '{cat}' for '{src}' - coerced to 'other'")
            cat = "other"
        if cat == "unit" and tr.strip():
            print(f"{tag} [warn] {glossary.unit_translation_warning(src, tr)}")
        glossary.upsert(
            g,
            {
                "source": src,
                "variants": variants,
                "translation": tr,
                "definition": df,
                "context": context,
                "category": cat,
                "origin": "model",
                "first_seen_chapter": chapter_order,
            },
        )
        print(f"{tag} [ok] glossary + '{src}' -> '{tr}'")
        return

    addable = variants
    if min_occurrences > 0:
        current = [v for v in (existing.get("variants") or [])
                   if isinstance(v, str) and v]
        source_str = str(existing.get("source", ""))
        addable = []
        for v in variants:
            if v in current or v == source_str:
                addable.append(v)
                continue
            seen = glossary.count_in_text({"source": v, "variants": []}, corpus)
            if seen < min_occurrences:
                print(f"{tag} [glossary] skip variant '{v}' - {seen} occurrence(s) across the novel (min {min_occurrences})")
            else:
                addable.append(v)
    union_variants(existing, addable)

    if str(existing.get("translation", "")).strip().lower() == tr.strip().lower():
        return

    prompt = templates.fill(
        merge_template,
        {
            "existing_json": json.dumps(
                {k: existing.get(k) for k in ("source", "translation", "definition", "context", "category")},
                ensure_ascii=False,
            ),
            "proposed_json": json.dumps(proposal, ensure_ascii=False),
            "source": src,
            "translation": tr,
            "definition": df,
            "category": cat,
            "current_translation": str(existing.get("translation", "")),
            "current_definition": str(existing.get("definition", "")),
            "current_context": str(existing.get("context", "")),
            "current_category": str(existing.get("category", "")),
        },
        "glossary_merge.md",
    )
    resp = chat._chat(project_dir, cfg, "glossary", prompt, json_schema=schemas.MERGE_SCHEMA,
                 chapter=chapter)
    merged = llm_extract.extract_json(resp)
    if not isinstance(merged, dict):
        raise ValueError("merge response is not a JSON object")

    updated = dict(existing)
    for key in ("translation", "definition", "context", "category"):
        new_value = merged.get(key)
        if isinstance(new_value, str) and new_value.strip():
            if key == "category" and new_value not in glossary.CATEGORIES:
                print(f"{tag} [glossary] warn unknown category '{new_value}' for '{src}' - coerced to 'other'")
                updated["category"] = "other"
            else:
                updated[key] = new_value

    if updated.get("category") == "unit":
        text = glossary.unit_translation_warning(src, updated.get("translation"))
        if text:
            print(f"{tag} [warn] {text}")

    terms = g.setdefault("terms", [])
    for idx, term in enumerate(terms):
        if term is existing or term == existing:
            terms[idx] = updated
            print(f"{tag} [ok] glossary ~ '{src}' -> '{updated.get('translation', '')}'")
            return
    glossary.upsert(g, updated)



def pending_context_terms(g: dict) -> list[dict]:
    """The glossary entries that carry no story context yet."""
    pending = []
    for entry in g.get("terms", []):
        if not isinstance(entry, dict):
            continue
        if str(entry.get("context") or "").strip():
            continue
        pending.append(entry)
    return pending



def glossary_context_context(
    project_dir: Path, cfg: dict, file: str, g: dict, pending: list[dict],
) -> dict[str, str]:
    """The prompt context for the story-context backfill.

    Mirrors glossary_expand_context: the same source lines (leading
    chapter-title line dropped), the same translated body, the same
    chapter title. What is different is the subject: the terms that
    already exist and still have no context, with the lines they appear
    in, so the model can say how THIS story uses them.
    """
    paths = project.paths(project_dir)
    src_fm, src_body = project.read_chapter(paths["source"] / file)
    source_lines = src_body.split("\n")
    source_lines, _ = project.drop_leading_chapter_title(source_lines, src_fm)
    tr_fm, tr_body = project.read_chapter(paths["translated"] / file)
    title = str(tr_fm.get("title") or tr_fm.get("chapter_title")
                or src_fm.get("chapter_title") or "")
    return {
        "source_lang": templates._lang_name(cfg.get("source_lang", "")),
        "target_lang": templates._lang_name(cfg.get("target_lang", "")),
        "chapter_title": title,
        "chapter_file": file,
        "line_count": str(len(source_lines)),
        "source_lines": json.dumps(source_lines, ensure_ascii=False),
        "translation_lines": json.dumps(tr_body.split("\n"), ensure_ascii=False),
        "terms": _pending_terms_block(source_lines, pending),
        "feedback_section": "",
    }



def _pending_terms_block(source_lines: list[str], pending: list[dict]) -> str:
    """The terms that occur in these lines, each with the lines it is in."""
    blocks: list[str] = []
    for entry in pending:
        source = str(entry.get("source") or "")
        if not source:
            continue
        hits = [i for i, line in enumerate(source_lines) if source in line]
        if not hits:
            continue
        shown: list[str] = []
        for index in hits[:3]:
            start = max(0, index - 1)
            end = min(len(source_lines), index + 2)
            for number in range(start, end):
                shown.append(f"  line {number + 1}: {source_lines[number]}")
        definition = str(entry.get("definition") or "").strip()
        blocks.append(
            f"- {source} ({entry.get('translation', '')})"
            + (f" - {definition}" if definition else "")
            + "\n" + "\n".join(shown)
        )
    return "\n".join(blocks) if blocks else "(no term without a context occurs in this chapter)"



def apply_contexts(g: dict, contexts: list[dict]) -> tuple[int, list[str]]:
    """Write the model's story contexts onto the entries that lack one.

    An entry that already carries a context keeps it, and a context for a
    term that is not in the glossary is ignored. Returns (written,
    skipped).
    """
    written = 0
    skipped: list[str] = []
    by_source = {
        str(entry.get("source") or ""): entry
        for entry in g.get("terms", []) if isinstance(entry, dict)
    }
    for item in contexts:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "").strip()
        context = str(item.get("context") or "").strip()
        entry = by_source.get(source)
        if entry is None:
            skipped.append(source)
            continue
        if str(entry.get("context") or "").strip():
            continue
        if not context:
            continue
        entry["context"] = context
        written += 1
    return written, skipped



def expand_glossary_terms(
    project_dir: Path, cfg: dict, file: str, chapter_order: int, tag: str,
    g: dict, template: str, merge_template: str, ctx: dict[str, str],
    log_result: Callable[..., None] | None = None,
) -> tuple[list[str], list[str]]:
    """Run ONE glossary-expansion model call and apply its proposals.

    Shared by the pipeline's GLOSSARY_EXPAND stage and the `glossary expand`
    regeneration command, so both propose, gate, merge and report identically.
    `ctx` is the prompt context: the stage passes its own build_ctx(lines)
    (source/title/translation/glossary all already resolved); the command
    rebuilds the same keys from the translated chapter via
    glossary_expand_context().

    Returns (applied_sources, skipped_descriptions). A malformed proposal is
    skipped and reported -- one bad row must not lose the others -- but a
    provider failure (LLMExhausted) propagates so the caller aborts and the
    run can resume.
    """
    max_terms = int(util._cfg_value(cfg, "max_new_terms_per_chapter"))
    prompt = templates.fill(
        template,
        {**ctx, "max_terms": str(max_terms)},
        "glossary_expand.md",
    )
    resp = chat._chat(project_dir, cfg, "glossary", prompt,
                 json_schema=schemas.TERMS_SCHEMA, chapter=file)
    data = llm_extract.extract_json(resp)
    raw_terms = data.get("terms") if isinstance(data, dict) else None
    if not isinstance(raw_terms, list):
        raise ValueError("expected a 'terms' array")
    eligible = raw_terms[:max_terms]
    min_occ = int(util._cfg_value(cfg, "min_term_occurrences"))
    corpus = ""
    if min_occ > 0 and eligible:
        try:
            corpus = templates._gate_corpus(project_dir)
        except Exception as exc:
            print(f"{tag} [warn] occurrence gate disabled - source corpus "
                  f"unreadable: {type(exc).__name__}: {exc}")
            min_occ = 0
    applied_terms: list[str] = []
    skipped_terms: list[str] = []
    for proposal in eligible:
        try:
            _apply_glossary_proposal(
                g, proposal, chapter_order, cfg, merge_template, tag,
                project_dir, corpus=corpus, min_occurrences=min_occ,
                chapter=file)
            source = (proposal.get("source")
                      if isinstance(proposal, dict) else None)
            applied_terms.append(str(source))
        except PipelineError:
            raise
        except Exception as exc:
            print(f"{tag} [warn] skipped glossary proposal: {exc}")
            skipped_terms.append(
                f"{proposal.get('source') if isinstance(proposal, dict) else '?'}: {exc}")
    if log_result is not None:
        log_result("glossary_expand", proposed=len(raw_terms),
                   eligible=len(eligible), applied=applied_terms,
                   skipped=skipped_terms)
    return applied_terms, skipped_terms



def glossary_expand_context(project_dir: Path, cfg: dict, file: str,
                            g: dict) -> dict[str, str]:
    """The GLOSSARY_EXPAND prompt context for an already-translated chapter.

    Mirrors _run_chapter's build_ctx(lines) at the moment the stage runs:
    source lines (leading chapter-title line dropped), the translated body as
    `translation_lines`, the contextual glossary rendering, and the chapter
    title from the translated frontmatter. The regeneration command has no
    pipeline state, so it derives exactly these values from disk instead of
    reconstructing a half-state.
    """
    paths = project.paths(project_dir)
    src_fm, src_body = project.read_chapter(paths["source"] / file)
    source_lines = src_body.split("\n")
    source_lines, _ = project.drop_leading_chapter_title(source_lines, src_fm)
    tr_fm, tr_body = project.read_chapter(paths["translated"] / file)
    title = str(tr_fm.get("title") or tr_fm.get("chapter_title")
                or src_fm.get("chapter_title") or "")
    pairs = glossary.contextual(
        g, "\n".join(source_lines),
        int(util._cfg_value(cfg, "contextual_glossary_cap")))
    return {
        "source_lang": templates._lang_name(cfg.get("source_lang", "")),
        "target_lang": templates._lang_name(cfg.get("target_lang", "")),
        "chapter_title": title,
        "chapter_file": file,
        "line_count": str(len(source_lines)),
        "source_lines": json.dumps(source_lines, ensure_ascii=False),
        "translation_lines": json.dumps(tr_body.split("\n"), ensure_ascii=False),
        "glossary": glossary.render_contextual(pairs),
        "feedback_section": "",
    }



def _cleanup_drift_signals(project_dir: Path, cfg: dict, tpl: str,
                           signals: list[dict], source_body: str,
                           tag: str, chapter: str | None = None
                           ) -> tuple[list[dict], dict | None]:
    """Ask the glossary job whether balance drift-signal terms deserve
    glossary entries; the mundane ones are slated for retirement. Runs on
    advisory drift signals, not gate failures. Returns (signals_to_keep,
    pending_cleanup): pending_cleanup is None when nothing is to be retired,
    else {"retirements": [{source, reason}], "kept_sources": [str]}. The
    CALLER applies the retirements only after the translation is accepted --
    retiring on a rejected attempt could delete good terms based on a bad
    translation. On any error keeps every signal, retires nothing."""
    try:
        term_list = "\n".join(
            f"- {s['source']} translates to \"{s['translation']}\" — source "
            f"{s['src_count']}x, canonical rendering {s['tgt_count']}x"
            for s in signals
        )
        sample_lines: list[str] = []
        seen: set[str] = set()
        for s in signals:
            taken = 0
            for line in source_body.split("\n"):
                if taken >= 2 or len(sample_lines) >= 12:
                    break
                stripped = line.strip()
                if stripped and s["source"] in line and stripped not in seen:
                    seen.add(stripped)
                    sample_lines.append(stripped)
                    taken += 1
        ctx = {
            "source_lang": templates._lang_name(cfg.get("source_lang", "")),
            "target_lang": templates._lang_name(cfg.get("target_lang", "")),
            "term_list": term_list,
            "sample_lines": "\n".join(sample_lines) if sample_lines else "(none)",
        }
        prompt = templates.fill(tpl, ctx, "glossary_cleanup.md")
        resp = chat._chat(project_dir, cfg, "glossary", prompt, json_schema=schemas.CLEANUP_SCHEMA,
                     chapter=chapter)
        data = llm_extract.extract_json(resp)
        decisions = data.get("decisions") if isinstance(data, dict) else None
        if not isinstance(decisions, list):
            raise ValueError("expected a 'decisions' array")
        signal_sources = {s["source"] for s in signals}
        retirements: list[dict[str, str]] = []
        for decision in decisions:
            if not isinstance(decision, dict) or decision.get("keep") is not False:
                continue
            src = decision.get("source")
            if not (isinstance(src, str) and src in signal_sources):
                continue
            if any(r["source"] == src for r in retirements):
                continue
            reason = decision.get("reason")
            retirements.append({
                "source": src,
                "reason": reason if isinstance(reason, str) and reason.strip() else "mundane term",
            })
        if not retirements:
            return signals, None
        removed_set = {r["source"] for r in retirements}
        kept = [s for s in signals if s["source"] not in removed_set]
        return kept, {
            "retirements": retirements,
            "kept_sources": [s["source"] for s in signals],
        }
    except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
        raise
    except Exception as exc:
        logger.log_event(project_dir, {
            "event": "degraded", "chapter": chapter, "where": "glossary_cleanup",
            "reason": f"{type(exc).__name__}: {exc} - keeping all signals, "
                      "retiring nothing",
        })
        print(f"{tag} [warn] glossary cleanup failed - keeping all signals: {exc}")
        return signals, None



def _apply_pending_cleanup(project_dir: Path, pending: dict, chapter: str, tag: str) -> bool:
    """Apply retirement decisions deferred from BALANCE. Runs only after the
    FAITH gate accepted the translation; a rejected attempt's decisions are
    dropped, never written. Returns True when glossary.json changed (callers
    must reload their in-memory copy so a later save cannot resurrect the
    retired terms)."""
    removed = glossary.retire(project_dir, [r["source"] for r in pending["retirements"]])
    removed_set = set(removed)
    event: dict[str, Any] = {"event": "glossary_cleanup"}
    if chapter:
        event["chapter"] = chapter
    event["removed"] = [
        {"source": r["source"], "reason": r["reason"]}
        for r in pending["retirements"] if r["source"] in removed_set
    ]
    event["kept"] = [s for s in pending["kept_sources"] if s not in removed_set]
    logger.log_event(project_dir, event)
    for r in event["removed"]:
        print(f"{tag} [glossary] retired mundane term '{r['source']}' ({r['reason']})")
    return bool(removed)



def _investigate_glossary_rejection(project_dir: Path, cfg: dict, g: dict,
                                    file: str, source_lines: list[str],
                                    lines: list[str], tag: str,
                                    enabled: bool) -> dict | None:
    """On a FAITH rejection, ask whether the glossary over-bound this chapter.

    Returns the investigation result for the caller's remediation policy
    (_handle_overbind), or None when the pre-filter declined the chapter, the
    investigation is disabled, or every call failed. The stdout report stays
    the same; the deciding has moved to the policy, which is what turns the
    old report-only diagnosis into the retire auto-fix and the whipsaw
    stop.

    The free deterministic pre-filter is what makes this affordable: a
    rejection only reaches the model when this same chapter also declined a
    pinned term -- rendered it below the usage floor, or not at all -- so the
    many rejections with nothing to do with the glossary cost no calls at all
    (glossary.verify.investigate_faith).

    Deferred import: glossary.verify imports this package; the import stays
    function-local.

    A model failure is reported and swallowed. The FAITH verdict that
    triggered this is already recorded, and losing the chapter's diagnostic
    must not turn into losing the chapter -- llm.errors.LLMFatal still propagates,
    because a provider that will never answer is not a one-batch problem.
    """
    if not enabled:
        return None
    from lib.glossary import verify as verify_mod
    try:
        result = verify_mod.investigate_faith(
            project_dir, cfg, g, file, source_lines, lines)
    except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
        raise
    except Exception as exc:
        print(f"{tag} [warn] glossary investigation skipped: "
              f"{type(exc).__name__}: {exc}")
        return None
    if not result["considered"] and not result["errors"]:
        return None
    logger.log_event(project_dir, {
        "event": "faith_glossary_investigation", "chapter": file,
        "considered": result["considered"],
        "candidates": result["candidates"],
        "findings": result["findings"],
        "contaminated_terms": [t["source"]
                               for t in result["contaminated_terms"]],
        "calls": result["calls"],
        "errors": result["errors"],
    })
    if not result["considered"]:
        for error in result["errors"]:
            print(f"{tag} [warn] {error}")
        return None
    for term in result["contaminated_terms"]:
        reason = term["reason"].strip()
        print(f"{tag} [warn] glossary over-binding: forcing {term['source']!r} "
              f"as {term['pinned']!r} mistranslates this chapter"
              + (f" - {reason}" if reason else "")
              + "; fix the glossary entry, not the translation")
    for error in result["errors"]:
        print(f"{tag} [warn] glossary investigation: {error}")
    return result



def _glossary_terms_snapshot(g: dict) -> dict[str, dict]:
    """The terms of a glossary as they stand BEFORE a stage mutates them,
    keyed by source. It is the baseline _save_glossary_changes diffs
    against, so "what this stage changed" is a fact about the file rather
    than an assumption about which proposals were applied."""
    return {str(t.get("source", "")): t
            for t in (g.get("terms") or []) if isinstance(t, dict)}



def _save_glossary_changes(project_dir: Path, g: dict,
                           before: dict[str, dict]) -> None:
    """Persist THIS stage's glossary changes onto the CURRENT on-disk file.

    The pipeline holds an in-memory glossary loaded when the chapter
    started; writing that copy back wholesale reverts every edit made to
    glossary.json while the chapter was in flight (a human fixing a term
    from the orchestrator's glossary page, a review fix retiring a mundane
    entry, another tool's cleanup) -- silently, because the write succeeds.

    So the write is a DIFF: only the entries this stage changed are carried
    onto a freshly loaded copy, plus the removals it made (a retirement must
    not be resurrected). Everything else on disk is left exactly as it is,
    and the stage's own changes still land.

    The in-memory `g` stays authoritative for the CHAPTER that is running:
    the translation itself was produced against it, and the glossary the
    next chapter reads is the file this writes.
    """
    fresh = glossary.load(project_dir)
    changed = False
    live = {str(t.get("source", "")): t
            for t in (g.get("terms") or []) if isinstance(t, dict)}
    for source, term in live.items():
        if not source or before.get(source) == term:
            continue
        glossary.upsert(fresh, term)
        changed = True
    for source in before:
        if source and source not in live:
            terms = fresh.get("terms") or []
            for idx, item in enumerate(terms):
                if isinstance(item, dict) and item.get("source") == source:
                    del terms[idx]
                    changed = True
                    break
    if changed:
        glossary.save(project_dir, fresh)



def _record_term_declines(project_dir: Path, cfg: dict, g: dict, state: dict,
                          file: str, source_body: str,
                          lines: list[str], tag: str) -> list[str]:
    """Append this attempt's declined pinned terms to state["term_declines"].

    Free arithmetic (glossary.verify.declined_terms -- the same rows the balance
    advisory and the investigation's pre-filter classify on), recorded once
    per full attempt, on its FIRST FAITH failure (patch round 0). A
    rejection inside a patch round records nothing -- no entry, no
    replacement, no event -- so the history is exactly the one a run without
    patching would build, and a patch can never manufacture the
    decline/comply/decline sawtooth on its own. The history is what
    _contested_term reads for the whipsaw pattern, so it must survive
    resumes like every other piece of chapter state; a None entry would mean the counting itself failed, which
    is not a shape this caller can produce (VALIDATE has already guaranteed
    the line counts match by the time FAITH runs) but the detector treats
    defensively anyway.
    """
    from lib.glossary import verify as verify_mod
    declined = verify_mod.declined_terms(cfg, g, source_body, lines)
    state.setdefault("term_declines", []).append(declined)
    logger.log_event(project_dir, {"event": "term_declines", "chapter": file,
                                   "attempt": int(state.get("attempt", 0)) + 1,
                                   "declined": declined})
    return declined



def _contested_term(history: list[list[str] | None]) -> str | None:
    """The term a FAITH retry loop is whipsawing on, or None.

    The pattern, across attempts that all FAILED faithfulness: the term was
    declined (its canonical rendering below floor or absent), then an attempt
    RENDERED it adequately -- and was still rejected -- then an attempt
    declined it again. The reviewer punished the decline, punished the
    compliance, and punished the reversion; no attempt 4 can satisfy both
    instructions, because they come from two authorities (the balance drift
    signal's verbatim demand and the reviewer's own reading of the referent)
    disagreeing about the same lines. That is the structural fault: the fix
    is adjudicating the glossary entry, not another translation.

    None entries are unknown attempts (counting failed) and break no chain:
    a sawtooth needs an observed decline, an observed compliance, and an
    observed re-decline in that order. The LATEST term wins, so with several
    contested terms the report names the one still alive at the end.
    """
    for k in range(len(history) - 1, -1, -1):
        current = history[k]
        if not current:
            continue
        for source in current:
            for j in range(k):
                middle = history[j]
                if middle is None or source in middle:
                    continue
                if any(h is not None and source in h
                       for h in history[:j]):
                    return source
    return None



def _handle_overbind(project_dir: Path, cfg: dict, state: dict,
                     file: str, tag: str, result: dict | None,
                     max_attempts: int) -> list[str]:
    """The FAITH-rejection remediation policy: what the retry loop does about
    a rejection the evidence says retranslation cannot fix.

    Returns the sources retired THIS rejection (empty when none). Three
    outcomes, in the order the caller applies them:

    - The investigation confirmed over-bound terms with a "retire" action
      (every confirming verdict called the entry itself the fault): retire
      them on the spot via glossary.retire (reason logged, event recorded),
      so the retry translates against the corrected glossary. When that
      retirement lands on the attempt the cap is about to enforce, a single
      fix-retry is granted past max_attempts -- the corrected constraint
      never got a fair test otherwise. Per chapter the grant is capped at
      one (state["glossary_fix_retries"]) so fix-retry cannot become its own
      loop.
    - Confirmed terms with a "keep" action: the fault is narrower than the
      entry, and deletion is a human decision. Warn only; the loop continues
      normally.
    - A contested term (the whipsaw) is the CALLER's stop decision, and it
      must be taken after the retirement above has had its effect: a retired
      term's constraint is gone and with it the contradiction, so a whipsaw
      term that was just retired gets the same fix-retry as any other fix
      instead of the stop.

    glossary_overbind_autofix gates ONLY the retirement: the whipsaw stop is
    the loop refusing to burn attempts on a proven contradiction, not a
    mutation, and needs no flag.
    """
    retired: list[str] = []
    terms = (result or {}).get("contaminated_terms") or []
    if terms and bool(util._cfg_value(cfg, "glossary_overbind_autofix")):
        already = set(state.setdefault("glossary_fixed", []))
        todo = [t for t in terms
                if t.get("action") == "retire" and t["source"] not in already]
        if todo:
            removed = glossary.retire(project_dir, [t["source"] for t in todo])
            retired = [t["source"] for t in todo if t["source"] in removed]
            if retired:
                removed_set = set(retired)
                state["glossary_fixed"].extend(retired)
                logger.log_event(project_dir, {
                    "event": "glossary_overbind_fix", "chapter": file,
                    "removed": [{"source": t["source"],
                                 "reason": (t.get("reason") or "").strip()}
                                for t in todo if t["source"] in removed_set],
                })
                for t in todo:
                    if t["source"] in removed_set:
                        print(f"{tag} [glossary] retired over-bound term "
                              f"'{t['source']}' ({(t.get('reason') or '').strip()})")
                print(f"{tag} [ok] glossary auto-fix applied - the retry "
                      "translates against the corrected glossary")
                if int(state.get("attempt", 0)) + 1 >= max_attempts and (
                        int(state.get("glossary_fix_retries", 0)) < 1):
                    state["glossary_fix_retry"] = True
    for t in terms:
        if t.get("action") != "retire":
            print(f"{tag} [warn] glossary over-binding needs a human decision: "
                  f"forcing {t['source']!r} as {t['pinned']!r} mistranslates "
                  f"this chapter - {(t.get('reason') or '').strip()}")
    return retired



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
                 verify_on_faith: bool = True) -> tuple[str, dict, list[str]]:
    """The staged pipeline proper. Returns (outcome, state, stages_run) so
    the lifecycle wrapper can report them; run_chapter owns the logging."""
    stem = Path(file).stem
    stages_run: list[str] = []
    attempts_run = 0

    if force:
        for artifact in (f"{stem}.state.json", f"{stem}.md", f"{stem}.lines.json"):
            (paths["draft"] / artifact).unlink(missing_ok=True)
        (paths["translated"] / file).unlink(missing_ok=True)
        (tn.notes_path(project_dir, file)).unlink(missing_ok=True)
        (tn.dropped_path(project_dir, file)).unlink(missing_ok=True)
        print(f"{tag} [init] force: removed previous draft and translated artifacts")

    state = state_mod.load_state(paths["draft"], file)
    if state is None:
        state = {
            "stage": "TRANSLATE",
            "attempt": 0,
            "feedback": [],
            "title": None,
            "lines": None,
            "chunks": None,
            "notes": None,
            "rejected": None,
            "term_declines": [],
            "glossary_fixed": [],
            "updated_at": "",
            "pipeline": state_mod.STATE_VERSION,
        }
    state.setdefault("stage", "TRANSLATE")
    state.setdefault("attempt", 0)
    state.setdefault("feedback", [])
    state.setdefault("title", None)
    state.setdefault("lines", None)
    state.setdefault("chunks", None)
    state.setdefault("notes", None)
    state.setdefault("rejected", None)
    state.setdefault("term_declines", [])
    state.setdefault("glossary_fixed", [])
    if not util._is_count(state.get("patch_attempts")):
        state["patch_attempts"] = 0

    if state["stage"] not in STAGES:
        state["stage"] = "TRANSLATE"
    if state.get("pipeline") != state_mod.STATE_VERSION:
        if state["stage"] in ("GLOSSARY_EXPAND", "FAITH"):
            state["stage"] = "FAITH"
        state["pipeline"] = state_mod.STATE_VERSION
    rescued_mark: Any = None
    rescued = False
    if state["stage"] == "PATCH" and not patching._valid_patch_job(state.get("patch")):
        stale_job = state.pop("patch", None)
        rescued_mark = (stale_job.get("feedback_mark")
                        if isinstance(stale_job, dict) else None)
        if not util._is_count(rescued_mark):
            rescued_mark = state.get("patch_feedback_mark")
        rescued = True
        state["stage"] = "FAITH"
    if _STAGE_IDX[state["stage"]] > _STAGE_IDX["TRANSLATE"] and (
        state["lines"] is None or state["title"] is None
    ):
        state["stage"] = "TRANSLATE"
    if state["stage"] == "TRANSLATE":
        state.pop("patch", None)
        state.pop("patch_feedback_mark", None)
        state["patch_attempts"] = 0
    elif rescued:
        state.pop("patch_feedback_mark", None)
        if util._is_count(rescued_mark) and rescued_mark <= len(state["feedback"]):
            del state["feedback"][rescued_mark:]
    if _STAGE_IDX[state["stage"]] > _STAGE_IDX["TRANSLATE"]:
        print(f"{tag} [init] resuming at stage {state['stage']} (attempt {state['attempt']})")
    else:
        state["lines"] = None
        if not (isinstance(state.get("chunks"), list) and state["chunks"]):
            state["title"] = None

    project.set_status(manifest, file, "in-progress")
    project.save_manifest(project_dir, manifest)

    source_path = paths["source"] / file
    if not source_path.is_file():
        raise PipelineError(f"source chapter missing: {source_path}")
    fm, body = project.read_chapter(source_path)
    source_lines = body.split("\n")
    source_lines, dropped_title = project.drop_leading_chapter_title(source_lines, fm)
    if dropped_title:
        print(f"{tag} [init] leading chapter-title line handled via the title field")
    if not any(line.strip() for line in source_lines):
        print(f"{tag} [warn] {file}: source chapter has no content - marked needs-review")
        project.set_status(manifest, file, "needs-review")
        project.save_manifest(project_dir, manifest)
        return "needs-review", state, stages_run, attempts_run
    body_for_counts = "\n".join(source_lines)
    chapter_order = int(entry.get("order", 0))
    events._log_chapter_start(project_dir, file, entry, force, state, len(source_lines))

    templates_dir = paths["templates"]
    tpl_translation = templates._load_template(templates_dir, "translation.md")
    tpl_glossary_expand = templates._load_template(templates_dir, "glossary_expand.md")
    tpl_glossary_merge = templates._load_template(templates_dir, "glossary_merge.md")
    tpl_glossary_cleanup = templates._load_template(templates_dir, "glossary_cleanup.md")
    tpl_faithfulness = templates._load_template(templates_dir, "faithfulness.md")
    faith_anchored = '"issues": [' in tpl_faithfulness
    tpl_tn_generate = templates._load_template(templates_dir, "tn_generate.md")

    max_attempts = int(util._cfg_value(cfg, "max_attempts"))
    g = glossary.load(project_dir)
    try:
        characters_enabled = bool(util._cfg_value(cfg, "characters_enabled"))
    except Exception:
        characters_enabled = bool(config.DEFAULTS["characters_enabled"])
    char_data, char_reason = (characters.read(project_dir) if characters_enabled
                              else (characters.empty(), None))

    novel_info = project.load_novel_info(project_dir)
    style_summary, _style_tier = styles.resolve_style(project_dir, novel_info)
    style_profile = novel_info.get("style_profile")
    style_profile = style_profile if isinstance(style_profile, dict) else {}
    novel_background = str(
        novel_info.get("background") or style_profile.get("background") or ""
    ).strip()

    prev_recap = story.ensure_recap(project_dir, cfg, manifest, file, tag)
    recap_section = story.story_part(prev_recap)
    neighbor_section = templates.build_neighbor_section(paths, manifest, file, cfg)

    def advance(next_stage: str) -> None:
        state["stage"] = next_stage
        state_mod.save_state(paths["draft"], file, state)

    def patch_round() -> int:
        """The pass within the current full attempt: 0 for its first pass,
        k after its k-th applied patch."""
        try:
            return int(state.get("patch_attempts", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def stage_enter(stage: str, detail: str = "") -> float:
        """Record a stage transition and start its clock. Returns the start
        time for stage_exit.

        Called just inside the stage's resume guard, so a resumed chapter
        enters only the stages it actually reaches and emits no TRANSLATE
        event. Every stage that runs also announces itself on stdout: the
        orchestrator's progress board advances the per-chapter seal chain
        from these lines, so a stage that stays silent can never be shown.
        `detail` is appended to that line verbatim (PATCH names its budget
        and target lines there).
        """
        if stage not in stages_run:
            stages_run.append(stage)
        attempt = int(state.get("attempt", 0) or 0) + 1
        print(f"{tag} [init] {stage} (attempt {attempt}){detail}")
        started = time.monotonic()
        logger.log_event(project_dir, {
            "event": "stage", "chapter": file, "stage": stage, "phase": "begin",
            "attempt": attempt, "round": patch_round()})
        return started

    def stage_exit(stage: str, started: float) -> None:
        """Close a stage transition. Reached only when the stage's body ran
        to completion -- a stage that raises out of the pipeline deliberately
        (PipelineError) leaves no end event, because it did not end, and the
        crash is recorded by chapter_end and the index close line."""
        logger.log_event(project_dir, {
            "event": "stage", "chapter": file, "stage": stage, "phase": "end",
            "attempt": int(state.get("attempt", 0) or 0) + 1,
            "round": patch_round(),
            "elapsed_s": round(time.monotonic() - started, 2)})

    def log_gate(stage: str, verdict: str, reasons: list[str]) -> None:
        """A gate verdict with the COMPLETE reason list -- attempt_failed
        truncates feedback to the last three, so without this the earlier
        reasons exist nowhere in the log."""
        logger.log_event(project_dir, {
            "event": "gate", "chapter": file, "stage": stage,
            "verdict": verdict, "reasons": list(reasons),
            "round": patch_round()})

    def log_escalation(reason: str, detail: str = "") -> None:
        """One patch_escalated event, and its console line, for the full
        attempt that entered PATCH and is leaving the targeted path -- for
        the full-chapter retry, or, on `whipsaw`, for the needs-review stop.
        `reason` is one of patching.PATCH_ESCALATION_REASONS."""
        logger.log_event(project_dir, {
            "event": "patch_escalated", "chapter": file,
            "attempt": int(state["attempt"]) + 1, "reason": reason,
            **({"detail": detail} if detail else {})})
        outcome = ("chapter stops for review" if reason == "whipsaw"
                   else "full retranslation")
        print(f"{tag} [warn] patch escalated ({reason}) - {outcome}")

    def log_result(kind: str, **fields: Any) -> None:
        """The pipeline's reading of ONE model output: the verdict it
        accepted, the terms it proposed, the notes it kept. Tier 2, and
        unconditional -- this is what you want when model logging is off."""
        logger.log_event(project_dir, {"event": "result", "chapter": file,
                                       "kind": kind, **fields})

    def log_chunk(k: int, total: int, lo: int, hi: int, max_tokens: int,
                  attempt: int, outcome: str, problem: str = "") -> None:
        """Per-chunk bounds and outcome, so a multi-part chapter's packing
        and each part's corrective retry are readable without diffing
        prompts."""
        logger.log_event(project_dir, {
            "event": "chunk", "chapter": file, "index": k + 1, "total": total,
            "lo": lo + 1, "hi": hi, "max_tokens": max_tokens,
            "attempt": attempt, "outcome": outcome,
            **({"problem": problem} if problem else {}),
        })

    def log_feedback(stage: str) -> None:
        """The COMPLETE accumulated feedback history for this attempt, not
        the last three entries attempt_failed carries."""
        logger.log_event(project_dir, {
            "event": "feedback", "chapter": file, "stage": stage,
            "reasons": list(state["feedback"])})

    def balance_signals_section() -> str:
        """Render kept balance drift signals for the FAITH reviewer; empty
        when the counter found nothing worth flagging."""
        if not balance_signals:
            return ""
        return (
            "[Term Consistency Signals]\n"
            "Heuristic flags from the glossary balance script — the canonical "
            "rendering below was not found in the translation:\n"
            + "\n".join(f"- {item}" for item in balance_signals)
        )

    def build_ctx(translation_lines: list[str], feedback: str = "",
                  extra: dict[str, str] | None = None) -> dict[str, str]:
        ctx: dict[str, str] = {
            "source_lang": templates._lang_name(cfg.get("source_lang", "")),
            "target_lang": templates._lang_name(cfg.get("target_lang", "")),
            "chapter_title": str(fm.get("chapter_title", "")),
            "chapter_file": file,
            "line_count": str(len(source_lines)),
            "source_lines": json.dumps(source_lines, ensure_ascii=False),
            "translation_lines": json.dumps(translation_lines, ensure_ascii=False),
            "glossary": glossary_str,
            "feedback_section": feedback,
            "balance_signals_section": "",
            "speech_section": "",
            "style": style_summary,
            "background_section": templates.background_section(novel_background, recap_section),
        }
        if extra:
            ctx.update(extra)
        return ctx

    count_attempt = True
    while True:
        if count_attempt:
            attempts_run += 1
        count_attempt = True
        pairs = glossary.contextual(g, body_for_counts, int(util._cfg_value(cfg, "contextual_glossary_cap")))
        glossary_str = glossary.render_contextual(pairs)
        try:
            char_cap = int(util._cfg_value(cfg, "contextual_characters_cap"))
        except Exception:
            char_cap = int(config.DEFAULTS["contextual_characters_cap"])
        char_pairs = (characters.contextual(char_data, body_for_counts, char_cap)
                      if characters_enabled else [])
        char_section = characters.render_section(char_pairs)
        failed_stage: str | None = None
        patch_escalated = False
        start_idx = _STAGE_IDX.get(state["stage"], _STAGE_IDX["TRANSLATE"])

        if start_idx <= _STAGE_IDX["TRANSLATE"]:
            _t0 = stage_enter("TRANSLATE")
            try:
                logger.log_event(project_dir, {"event": "attempt", "chapter": file,
                                    "attempt": state["attempt"] + 1})
                max_out = int(util._cfg_value(cfg, "translate_max_output_tokens"))
                translator_blocks = config.provider_list(cfg, "translator")
                provider_max = min(
                    config.block_cap(b) for b in translator_blocks
                )
                chunking._check_translator_caps(translator_blocks, wire_cap=max_out)
                pack_cap = min(max_out, provider_max)
                chunking._note_token_cap(provider_max, max_out, pack_cap)
                escalated = chunking._escalated_cap(pack_cap, provider_max, max_out)
                plan = chunking._pack_chunks(source_lines, pack_cap, escalated,
                                    max_out)
                n_chunks = len(plan)
                src_total = len(source_lines)
                completed = [c for c in (state.get("chunks") or [])
                             if isinstance(c, list)]
                if (len(completed) > n_chunks
                        or any(len(completed[i]) != plan[i][1] - plan[i][0]
                               or not all(isinstance(ln, str) for ln in completed[i])
                               for i in range(len(completed)))):
                    print(f"{tag} [warn] saved chunks do not match the current packing "
                          "(source or config changed?) - retranslating from scratch")
                    completed = []
                tlines: list[str] = [ln for c in completed for ln in c]
                title: str | None = None
                if completed:
                    prev_title = state.get("title")
                    if isinstance(prev_title, str) and prev_title:
                        title = prev_title
                if 0 < len(completed) < n_chunks:
                    print(f"{tag} [init] resuming translation at part "
                          f"{len(completed) + 1}/{n_chunks} "
                          f"({len(tlines)} lines already done)")
                for k in range(len(completed), n_chunks):
                    lo, hi, call_max_tokens = plan[k]
                    chunk = source_lines[lo:hi]
                    expected = list(range(lo + 1, hi + 1))
                    if n_chunks > 1:
                        print(f"{tag} [init] translating part {k + 1}/{n_chunks} (lines {lo + 1}-{hi})")
                    numbered = [{"i": lo + j + 1, "t": ln} for j, ln in enumerate(chunk)]
                    if k == 0 or not tlines:
                        chunk_background = templates.background_section(
                            novel_background, recap_section, neighbor_section,
                            char_section
                        )
                    else:
                        tail = [ln for ln in tlines if ln.strip()][-2:]
                        continuity = (
                            "The final lines of the previous part, already translated "
                            "(for continuity only - do NOT retranslate them):\n"
                            + "\n".join(tail)
                        )
                        chunk_background = templates.background_section(
                            novel_background, recap_section, neighbor_section,
                            continuity.strip(), char_section
                        )
                    chunk_ctx = build_ctx(
                        [],
                        feedback=templates._feedback_section(state["feedback"], state["rejected"], lo, hi),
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
                    prompt = templates.fill(tpl_translation, chunk_ctx, "translation.md")
                    clines: list[str] | None = None
                    for chunk_attempt in (1, 2):
                        resp = chat._chat(
                            project_dir, cfg, "translator", prompt,
                            json_schema=schemas.TRANSLATION_SCHEMA,
                            max_tokens=call_max_tokens,
                            chapter=file,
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
                            prompt = templates.fill(tpl_translation, retry_ctx, "translation.md")
                        else:
                            log_chunk(k, n_chunks, lo, hi, call_max_tokens,
                                      chunk_attempt, "failed", problem)
                            raise ValueError(f"TRANSLATE {problem}")
                    log_chunk(k, n_chunks, lo, hi, call_max_tokens,
                              chunk_attempt, "ok")
                    tlines.extend(clines)
                    completed.append(clines)
                    state["chunks"] = completed
                    if title is not None:
                        state["title"] = title
                    state_mod.save_state(paths["draft"], file, state)
                state.pop("chunks", None)
                state["title"] = title or ""
                state["lines"] = tlines
                project.write_chapter(
                    paths["draft"] / f"{stem}.md", {**fm, "title": title}, "\n".join(tlines)
                )
                (paths["draft"] / f"{stem}.lines.json").write_text(
                    json.dumps({"title": title, "lines": tlines}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n",
                )
            except PipelineError:
                raise
            except Exception as exc:
                state["feedback"].append(f"TRANSLATE failed: {type(exc).__name__}: {exc}")
                failed_stage = "TRANSLATE"
            stage_exit("TRANSLATE", _t0)

        lines: list[str] = []
        balance_signals: list[str] = []
        pending_cleanup: dict | None = None
        if failed_stage is None:
            lines = list(state["lines"] or [])

        if failed_stage is None and start_idx <= _STAGE_IDX["VALIDATE"]:
            _t0 = stage_enter("VALIDATE")
            advance("VALIDATE")
            issues: list[str] = []
            if len(lines) != len(source_lines):
                issues.append(
                    f"line count mismatch: source has {len(source_lines)} lines "
                    f"but translation has {len(lines)}"
                )
            else:
                for i, (src, dst) in enumerate(zip(source_lines, lines), start=1):
                    if not src.strip() and dst.strip():
                        issues.append(f"Line {i}: source line is empty but translation is not")
                    elif src.strip() and not dst.strip():
                        issues.append(f"Line {i}: translation line is empty but source is not")
                speech = findings.check_speech(source_lines, lines)
                refusals = findings.refusal_findings(speech)
                state["findings"] = findings.report_findings(speech)
                if refusals:
                    issues.extend(
                        findings.feedback_lines(refusals, source_lines, lines))
                    _check_refusal_rate(cfg, file, refusals, len(source_lines))
            if issues:
                state["feedback"].extend(issues)
                log_gate("VALIDATE", "fail", issues)
                failed_stage = "VALIDATE"
            stage_exit("VALIDATE", _t0)

        if failed_stage is None and start_idx <= _STAGE_IDX["BALANCE"]:
            _t0 = stage_enter("BALANCE")
            advance("BALANCE")
            try:
                drift_signals, warnings, over_count = balance.check(
                    pairs,
                    lines,
                    util._cfg_value(cfg, "min_term_coverage"),
                    util._cfg_value(cfg, "fuzzy_max_distance"),
                )
                if drift_signals or warnings or over_count:
                    logger.log_event(project_dir, {
                        "event": "balance_advisory", "chapter": file,
                        "drift_signals": [f["message"] for f in drift_signals],
                        "warnings": warnings, "over_count": over_count,
                    })
                if warnings:
                    for warning in warnings[:5]:
                        print(f"{tag} [warn] balance advisory: {warning}")
                    if len(warnings) > 5:
                        print(f"{tag} [warn] ... and {len(warnings) - 5} more (see logs)")
                if drift_signals:
                    if util._cfg_value(cfg, "glossary_auto_cleanup"):
                        drift_signals, pending_cleanup = _cleanup_drift_signals(
                            project_dir, cfg, tpl_glossary_cleanup,
                            drift_signals, body_for_counts, tag, chapter=file,
                        )
                    for f in drift_signals:
                        print(f"{tag} [warn] balance drift signal: {f['message']}")
                    balance_signals = [f["message"] for f in drift_signals]
            except PipelineError:
                raise
            except Exception as exc:
                print(f"{tag} [warn] balance check failed - continuing: {type(exc).__name__}: {exc}")
                logger.log_event(project_dir, {
                    "event": "balance_advisory", "chapter": file,
                    "error": f"{type(exc).__name__}: {exc}",
                })
            stage_exit("BALANCE", _t0)

        investigation = None
        faith_rejected = False
        faith_errored = False
        faith_verdict: Any = None
        feedback_mark = len(state["feedback"])
        if failed_stage is None and start_idx <= _STAGE_IDX["FAITH"]:
            _t0 = stage_enter("FAITH")
            advance("FAITH")
            try:
                faith_extra = {
                    "balance_signals_section": balance_signals_section(),
                    "background_section": templates.background_section(
                        novel_background, recap_section, neighbor_section,
                        char_section
                    ),
                }
                if faith_anchored:
                    faith_extra["source_lines"] = json.dumps(
                        [{"i": n, "t": ln}
                         for n, ln in enumerate(source_lines, start=1)],
                        ensure_ascii=False)
                    faith_extra["translation_lines"] = json.dumps(
                        [{"i": n, "t": ln}
                         for n, ln in enumerate(lines, start=1)],
                        ensure_ascii=False)
                prompt = templates.fill(
                    tpl_faithfulness,
                    build_ctx(lines, extra=faith_extra),
                    "faithfulness.md",
                )
                resp = chat._chat(project_dir, cfg, "reviewer", prompt,
                              json_schema=(schemas.VERDICT_SCHEMA if faith_anchored
                                           else schemas.LEGACY_VERDICT_SCHEMA),
                              chapter=file)
                data = llm_extract.extract_json(resp)
                verdict = data.get("verdict") if isinstance(data, dict) else None
                reasons = data.get("reasons") if isinstance(data, dict) else None
                issues = (data.get("issues")
                          if faith_anchored and isinstance(data, dict) else None)
                stale_mark = state.pop("patch_feedback_mark", None)
                if util._is_count(stale_mark) and stale_mark <= len(state["feedback"]):
                    del state["feedback"][stale_mark:]
                if verdict != "SUCCESS":
                    if faith_anchored:
                        faith_verdict = data
                    fb = (
                        [str(r) for r in reasons if str(r).strip()]
                        if isinstance(reasons, list)
                        else []
                    )
                    if not fb and faith_anchored:
                        fb = patching._issues_feedback(issues)
                    if not fb:
                        fb = ["faithfulness review rejected the translation without giving reasons"]
                    feedback_mark = len(state["feedback"])
                    state["feedback"].extend(fb)
                    log_gate("FAITH", "fail", fb)
                    if faith_anchored:
                        log_result("faithfulness", verdict=verdict,
                                   reasons=fb, accepted=False,
                                   issues=issues if isinstance(issues, list) else [])
                    else:
                        log_result("faithfulness", verdict=verdict,
                                   reasons=fb, accepted=False)
                    failed_stage = "FAITH"
                    faith_rejected = True
                    if patch_round() == 0:
                        _record_term_declines(project_dir, cfg, g, state, file,
                                              body_for_counts, lines, tag)
                    investigation = _investigate_glossary_rejection(
                        project_dir, cfg, g, file, source_lines, lines, tag,
                        verify_on_faith)
                else:
                    log_gate("FAITH", "pass", [])
                    log_result("faithfulness", verdict=verdict,
                               reasons=[], accepted=True)
                    if patch_round() > 0:
                        logger.log_event(project_dir, {
                            "event": "patch_resolved", "chapter": file,
                            "attempt": int(state["attempt"]) + 1,
                            "patches": patch_round()})
            except PipelineError:
                raise
            except Exception as exc:
                state["feedback"].append(f"FAITH review failed: {type(exc).__name__}: {exc}")
                log_gate("FAITH", "error", [f"{type(exc).__name__}: {exc}"])
                failed_stage = "FAITH"
                faith_errored = True
            stage_exit("FAITH", _t0)
            if faith_rejected:
                retired = _handle_overbind(project_dir, cfg, state, file, tag,
                                           investigation, max_attempts)
                if retired:
                    g = glossary.load(project_dir)
                contested = _contested_term(state.get("term_declines") or [])
                if contested is not None and contested not in retired:
                    entry = glossary.find(g, contested)
                    pinned = str((entry or {}).get("translation") or "?")
                    diagnosis = (
                        f"glossary pin contested: '{contested}' -> '{pinned}' - "
                        "the review demanded the canonical rendering, failed "
                        "the attempt that rendered it, and failed the attempt "
                        "that declined it again; no retranslation can satisfy "
                        "both. Adjudicate the glossary entry, then re-run the "
                        "chapter.")
                    state["feedback"].append(diagnosis)
                    logger.log_event(project_dir, {
                        "event": "term_whipsaw", "chapter": file,
                        "term": contested, "pinned": pinned,
                        "decline_history": list(state["term_declines"])})
                    if patch_round() > 0:
                        log_escalation("whipsaw")
                    state.pop("glossary_fix_retry", None)
                    state_mod.save_state(paths["draft"], file, state)
                    print(f"{tag} [FAIL] FAITH failed "
                          f"(attempt {int(state['attempt']) + 1}/{max_attempts})")
                    for item in state["feedback"]:
                        print(f"{tag} [FAIL] feedback: {item}")
                    print(f"{tag} [FAIL] {diagnosis}")
                    print(f"{tag} [FAIL] stopped retranslation - marked needs-review")
                    project.set_status(manifest, file, "needs-review")
                    project.save_manifest(project_dir, manifest)
                    return "needs-review", state, stages_run, attempts_run
                try:
                    targets = patching._select_patch_targets(faith_verdict, source_lines, cfg,
                                                    investigation, patch_round())
                except PipelineError:
                    raise
                except Exception:
                    targets = None
                if targets is not None:
                    verdict_issues = faith_verdict.get("issues") or []
                    state["patch"] = {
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
                        "feedback_mark": feedback_mark,
                    }
                    state["stage"] = "PATCH"
                    state_mod.save_state(paths["draft"], file, state)
                    count_attempt = False
                    continue

        if failed_stage is None and start_idx == _STAGE_IDX["PATCH"] and (
                not faith_anchored or chunking._patching_disabled(cfg)
                or patch_round() >= int(util._cfg_value(cfg, "patch_max_attempts"))):
            log_escalation("disabled")
            state.pop("patch", None)
            failed_stage = "FAITH"
            patch_escalated = True

        if failed_stage is None and start_idx == _STAGE_IDX["PATCH"]:
            job = state["patch"]
            targets = sorted(set(job["targets"]))
            patch_index = patch_round() + 1
            patch_budget = int(util._cfg_value(cfg, "patch_max_attempts"))
            _t0 = stage_enter(
                "PATCH",
                f": patch {patch_index}/{patch_budget}, lines "
                + ", ".join(str(t) for t in targets))
            patched: list[str] | None = None
            escalation: str | None = None
            escalation_detail = ""
            try:
                spans = patching._build_patch_windows(
                    source_lines, lines, targets,
                    int(util._cfg_value(cfg, "patch_context_window")))
                window_text = "\n".join(
                    "\n".join(source_lines[a - 1:b]) for a, b in spans)
                window_pairs = glossary.contextual(
                    g, window_text, int(util._cfg_value(cfg, "contextual_glossary_cap")))
                tpl_patch = templates._load_template(templates_dir, "translation_patch.md")
                prompt = templates.fill(
                    tpl_patch,
                    build_ctx(
                        lines,
                        extra={
                            "glossary": glossary.render_contextual(window_pairs),
                            "background_section": templates.background_section(
                                novel_background, recap_section, char_section),
                            "speech_section": patching._patch_speech_section(
                                source_lines, targets),
                            "issues_block": patching._render_patch_issues(
                                job["issues"], targets),
                            "windows_block": patching._render_patch_windows(
                                source_lines, lines, targets, spans),
                        },
                    ),
                    "translation_patch.md",
                )
                resp = chat._chat(
                    project_dir, cfg, "translator", prompt,
                    json_schema=schemas.PATCH_SCHEMA,
                    max_tokens=chunking._patch_max_tokens(cfg),
                    chapter=file, arbitration="patch")
                patched, escalation, escalation_detail = patching._check_patch_response(
                    resp, source_lines, lines, targets)
            except PipelineError:
                raise
            except Exception as exc:
                patched = None
                escalation = "error"
                escalation_detail = f"{type(exc).__name__}: {exc}"
            stage_exit("PATCH", _t0)
            if escalation is None and patched is not None:
                project.write_chapter(
                    paths["draft"] / f"{stem}.md",
                    {**fm, "title": state["title"]}, "\n".join(patched))
                (paths["draft"] / f"{stem}.lines.json").write_text(
                    json.dumps({"title": state["title"], "lines": patched},
                               ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n",
                )
                state["lines"] = patched
                state["patch_attempts"] = patch_index
                state["patch_feedback_mark"] = int(job["feedback_mark"])
                state.pop("patch", None)
                state["stage"] = "VALIDATE"
                state_mod.save_state(paths["draft"], file, state)
                non_empty = sum(1 for line in source_lines if line.strip())
                logger.log_event(project_dir, {
                    "event": "patch_applied", "chapter": file,
                    "attempt": int(state["attempt"]) + 1,
                    "patch": patch_index,
                    "target_lines": list(targets),
                    "fraction": round(len(targets) / max(1, non_empty), 4)})
                print(f"{tag} [ok] patch {patch_index}/{patch_budget} applied to "
                      f"{len(targets)} line(s) - re-verifying")
                count_attempt = False
                continue
            log_escalation(escalation or "error", escalation_detail)
            state.pop("patch", None)
            failed_stage = "FAITH"
            patch_escalated = True

        if failed_stage is None and start_idx <= _STAGE_IDX["GLOSSARY_EXPAND"]:
            _t0 = stage_enter("GLOSSARY_EXPAND")
            advance("GLOSSARY_EXPAND")
            if pending_cleanup is not None:
                if _apply_pending_cleanup(project_dir, pending_cleanup, file, tag):
                    g = glossary.load(project_dir)
                pending_cleanup = None
            before = _glossary_terms_snapshot(g)
            try:
                expand_glossary_terms(
                    project_dir, cfg, file, chapter_order, tag, g,
                    tpl_glossary_expand, tpl_glossary_merge, build_ctx(lines),
                    log_result=log_result)
            except PipelineError:
                raise
            except Exception as exc:
                print(f"{tag} [warn] glossary expansion failed: {type(exc).__name__}: {exc}")
            finally:
                _save_glossary_changes(project_dir, g, before)
            stage_exit("GLOSSARY_EXPAND", _t0)

        if (failed_stage is None and start_idx <= _STAGE_IDX["CHARACTER_UPDATE"]
                and characters_enabled):
            _t0 = stage_enter("CHARACTER_UPDATE")
            advance("CHARACTER_UPDATE")
            if char_reason is not None and not char_data.get("characters"):
                print(f"{tag} [warn] skipped character update: {char_reason}")
            else:
                if char_reason is not None:
                    print(f"{tag} [warn] {char_reason}")
                before_chars = characters.snapshot(char_data)
                modified: set[str] = set()
                flush_reasons: list[str] = []
                try:
                    tpl_character_extract = templates._load_template(templates_dir, "character_extract.md")
                    max_updates = int(util._cfg_value(cfg, "max_character_updates"))
                    prompt = templates.fill(
                        tpl_character_extract,
                        {**build_ctx(lines, extra={"known_characters": characters.render_known(char_pairs)}),
                         "max_character_updates": str(max_updates)},
                        "character_extract.md",
                    )
                    resp = chat._chat(project_dir, cfg, "characters", prompt,
                                 json_schema=schemas.CHARACTER_UPDATE_SCHEMA,
                                 chapter=file, arbitration="characters")
                    resp_data = llm_extract.extract_json(resp)
                    updates = resp_data.get("updates") if isinstance(resp_data, dict) else None
                    if not isinstance(updates, list):
                        raise ValueError("expected an 'updates' array")
                    char_data, modified, skipped = characters.apply_updates(
                        char_data, updates, file, g, max_updates=max_updates)
                    for reason in skipped:
                        print(f"{tag} [warn] skipped character update: {reason}")
                    log_result("character_update", proposed=len(updates),
                               applied=sorted(modified), skipped=skipped)
                except llm_errors.LLMFatal:
                    raise
                except Exception as exc:
                    print(f"{tag} [warn] character extraction failed - continuing: "
                          f"{type(exc).__name__}: {exc}")
                finally:
                    try:
                        flush_reasons = characters.save_diff(
                            project_dir, char_data, before_chars, modified)
                    except Exception as exc:
                        flush_reasons = [
                            f"characters.json could not be written "
                            f"({type(exc).__name__}: {exc}) - wrote nothing"]
                    for reason in flush_reasons:
                        print(f"{tag} [warn] {reason}")
                written = set() if any("wrote nothing" in r for r in flush_reasons) else {
                    s for s in modified
                    if not any(r in (f"characters: kept your edit to {s}",
                                     f"characters: kept your deletion of {s}",
                                     f"characters: {s} is no longer in the sheet - skipped")
                               for r in flush_reasons)}
                if written:
                    print(f"{tag} [ok] characters: {len(written)} updated "
                          f"({', '.join(sorted(written))})")
            stage_exit("CHARACTER_UPDATE", _t0)

        if failed_stage is None and start_idx <= _STAGE_IDX["TN_GENERATE"]:
            _t0 = stage_enter("TN_GENERATE")
            advance("TN_GENERATE")
            try:
                max_notes = int(util._cfg_value(cfg, "max_notes_per_chapter"))
                prompt = templates.fill(
                    tpl_tn_generate,
                    build_ctx(lines, extra={"max_notes": str(max_notes)}),
                    "tn_generate.md",
                )
                resp = chat._chat(project_dir, cfg, "annotator", prompt,
                              json_schema=schemas.NOTES_SCHEMA, chapter=file)
                data = llm_extract.extract_json(resp)
                raw_notes = data.get("notes") if isinstance(data, dict) else None
                if not isinstance(raw_notes, list):
                    raise ValueError("expected a 'notes' array")
                state["notes"] = raw_notes
                log_result("tn_generate", notes_returned=len(raw_notes))
            except PipelineError:
                raise
            except Exception as exc:
                print(f"{tag} [warn] note generation failed - continuing without notes: {exc}")
                state["notes"] = []
            stage_exit("TN_GENERATE", _t0)

        if failed_stage is None and start_idx <= _STAGE_IDX["TN_DEDUP"]:
            _t0 = stage_enter("TN_DEDUP")
            advance("TN_DEDUP")
            kept_notes, history, warnings, dropped = tn.process(
                state["notes"] or [],
                len(lines),
                chapter_order,
                tn.load_history(project_dir),
                int(util._cfg_value(cfg, "tn_gap_chapters")),
                bool(util._cfg_value(cfg, "tn_keep_low_confidence")),
                max_notes=int(util._cfg_value(cfg, "max_notes_per_chapter")),
            )
            tn.save_history(project_dir, history)
            state["notes"] = kept_notes
            for warning in warnings:
                print(f"{tag} [warn] {warning}")
            tn.save_dropped(project_dir, file, dropped)
            print(events._notes_report_line(tag, stem, kept_notes, dropped))
            log_result("tn_dedup", notes_returned=len(state["notes"] or []),
                       kept=len(kept_notes), dropped=len(dropped))
            stage_exit("TN_DEDUP", _t0)

        if failed_stage is None:
            _t0 = stage_enter("ASSEMBLE")
            advance("ASSEMBLE")
            out_path = paths["translated"] / file
            assemble.assemble(out_path, fm, state["title"] or "", list(lines))
            tn.save_notes(project_dir, file, list(lines), list(state["notes"] or []))
            try:
                findings.write_findings(
                    project_dir, file, list(state.get("findings") or []),
                    source_lines, list(lines))
            except OSError as exc:
                print(f"{tag} [warn] could not write the findings record: {exc}")
            (paths["draft"] / f"{stem}.state.json").unlink(missing_ok=True)
            project.set_status(manifest, file, "translated")
            try:
                project.save_manifest(project_dir, manifest)
            except OSError as exc:
                print(f"[warn] manifest update failed for {file}: {exc} - "
                      "chapter file is written; status stays in-progress")
            print(
                f"{tag} [ok] translated -> {out_path.name} "
                f"(title: {state['title']}, notes: {len(state['notes'] or [])})"
            )
            story.record_recap(project_dir, cfg, file,
                               state["title"] or "", "\n".join(lines),
                               prev_recap, tag)
            stage_exit("ASSEMBLE", _t0)
            return "translated", state, stages_run, attempts_run

        assert failed_stage is not None
        if not patch_escalated and patch_round() > 0:
            if failed_stage == "VALIDATE":
                log_escalation("validate")
            elif faith_errored:
                log_escalation("faith_error")
            elif not faith_anchored or chunking._patching_disabled(cfg):
                log_escalation("disabled")
            elif patch_round() >= int(util._cfg_value(cfg, "patch_max_attempts")):
                log_escalation("exhausted")
            else:
                log_escalation("untargetable")
        state["patch_attempts"] = 0
        state.pop("patch", None)
        state.pop("patch_feedback_mark", None)
        state["attempt"] = int(state["attempt"]) + 1
        state["stage"] = "TRANSLATE"
        if failed_stage != "TRANSLATE":
            state["chunks"] = []
        if lines:
            state["rejected"] = list(lines)
        state_mod.save_state(paths["draft"], file, state)
        log_feedback(failed_stage)
        logger.log_event(project_dir, {"event": "attempt_failed", "chapter": file,
                                    "attempt": state["attempt"], "stage": failed_stage,
                                    "feedback": list(state["feedback"][-3:])})
        print(f"{tag} [FAIL] {failed_stage} failed (attempt {state['attempt']}/{max_attempts})")
        if state.pop("glossary_fix_retry", False):
            state["glossary_fix_retries"] = int(state.get("glossary_fix_retries", 0)) + 1
            state_mod.save_state(paths["draft"], file, state)
            print(f"{tag} [init] glossary auto-fix landed on the final attempt "
                  "- retrying once with the corrected glossary")
        elif int(state["attempt"]) >= max_attempts:
            project.set_status(manifest, file, "needs-review")
            project.save_manifest(project_dir, manifest)
            for item in state["feedback"]:
                print(f"{tag} [FAIL] feedback: {item}")
            print(f"{tag} [FAIL] gave up after {state['attempt']} attempts - marked needs-review")
            return "needs-review", state, stages_run, attempts_run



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
