"""Glossary growth, cleanup and over-bind remediation: the helpers the
pipeline's GLOSSARY_EXPAND / BALANCE / FAITH stages and the glossary
regeneration commands share, so a proposal is gated, merged, retired and
reported identically wherever it is applied.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from lib import project
from lib.errors import PipelineError
from lib.glossary import store as glossary
from lib.llm import errors as llm_errors, extract as llm_extract
from lib.logs import logger
from lib.pipeline import chat, schemas, templates, util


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
