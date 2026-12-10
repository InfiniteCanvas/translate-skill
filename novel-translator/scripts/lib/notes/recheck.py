"""Re-evaluate translator's notes on already-translated chapters.

The `tn` subcommand's engine. Per chapter (manifest order): run the
annotator fresh over the source/translation pair (same tn_generate.md
template, guided schema, and [Background Information] frame -- novel
background plus the predecessor chapter's rolling story recap -- as the
pipeline's TN_GENERATE) and dedup through
notes.tn.process (same gap rule, history threading, and max_notes cap as
TN_DEDUP, with history saved after each successfully processed chapter),
then write the result to the notes/<stem>.json sidecar and the discarded
candidates to notes/<stem>.dropped.json. Legacy chapters whose notes are
still baked
into the markdown ("[^N]" markers + a "## Translator's Notes" section) are
detected up front, but the clean-markdown rewrite lands only after the
annotator succeeded -- a failed run leaves a legacy chapter byte-unchanged
(baked notes are the only copy on disk until the sidecar exists).
Annotator failures keep the existing notes/sidecar/history and never abort
the run -- the caller reports the failed files. A "successful" evaluation
that keeps ZERO notes over a chapter with a non-empty baseline counts as a
failure too: save_notes unlinks an empty sidecar (and the migration rewrite
would strip the only baked copy first), so the existing notes must win.
Eligibility problems (not translated, missing files) skip per chapter
instead of raising.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from lib import project, replace, vcs
from lib.glossary import store as glossary
from lib.notes import tn
from lib.story import recap as story
from lib.llm import errors as llm_errors, extract as llm_extract
from lib.pipeline import schemas, templates, util
from lib.pipeline import chat as chat_mod
from lib.pipeline.templates import fill


def _recap_part(recap_state: dict, manifest: list[dict], file: str) -> str:
    """The [Background Information] frame's recap part for re-checking
    `file`: the PREDECESSOR chapter's stored recap rendered through
    story.recap.story_part -- exactly what the pipeline's TN_GENERATE injects for
    this chapter -- or "" (first chapter, no state yet, no stored entry).
    Read-only: no LLM call, no backfill, no state writes; any surprise
    (malformed manifest, broken entry) degrades silently to "" so one bad
    chapter never aborts the run."""
    try:
        prev = story.predecessor(manifest, file)
        if prev is None:
            return ""
        entry = recap_state.get("chapters", {}).get(Path(prev).stem)
        if (isinstance(entry, dict) and isinstance(entry.get("recap"), str)
                and entry["recap"].strip()):
            return story.story_part(entry["recap"])
        return ""
    except Exception:
        return ""


def make_chat(project_dir: Path, cfg: dict,
              chapter: str) -> Callable[[str], str]:
    """A chapter-bound annotator call.

    Built per chapter, not once: cmd_tn never enters run_chapter, so a single
    closure could not know which chapter it was annotating, and every
    chapter's prompt/response would land in the project bucket with no chapter
    tag to attribute it to."""
    def chat(prompt: str) -> str:
        return chat_mod._chat(
            project_dir, cfg, "annotator", prompt,
            json_schema=schemas.NOTES_SCHEMA, chapter=chapter,
        )
    return chat


def _note_signatures(notes: list[dict]) -> list[tuple]:
    """Comparable form of a note set: (line, term, note, category) per
    entry, so 'changed' means the sidecar content really differs (a
    reworded note, a moved line, or a pure category change counts), not
    just a rewritten updated_at."""
    return [
        (
            note.get("line"),
            str(note.get("term", "")).strip(),
            str(note.get("note", "")).strip(),
            str(note.get("category", "")).strip(),
        )
        for note in notes
    ]


def recheck_chapters(
    project_dir: Path,
    manifest: list[dict],
    files: list[str],
    cfg: dict,
    dry_run: bool = False,
    chat: Callable[[str], str] | None = None,
) -> dict:
    """Re-run the annotator over the given translated chapters.

    chat overrides the LLM call (tests pass a stub); the default keeps the
    pipeline's per-project llm trace logging. dry_run performs the full
    evaluation (LLM calls included) but writes nothing -- not the legacy
    migration rewrite, not the sidecar, not tn_history.json. Returns
    {"scanned", "changed", "migrated", "notes_before", "notes_after",
    "failed": [files], "skipped": [files], "dry_run": bool}; note counts
    are totals across chapters (failed chapters count in neither, exactly
    like the annotator-exception path).
    """
    paths = project.paths(project_dir)
    prefix = "[dry-run] " if dry_run else ""

    def default_chat_for(chapter: str) -> Callable[[str], str]:
        return make_chat(project_dir, cfg, chapter)

    tpl = templates._load_template(paths["templates"], "tn_generate.md")
    max_notes = int(util._cfg_value(cfg, "max_notes_per_chapter"))
    gap = int(util._cfg_value(cfg, "tn_gap_chapters"))
    keep_low = bool(util._cfg_value(cfg, "tn_keep_low_confidence"))
    glossary_cap = int(util._cfg_value(cfg, "contextual_glossary_cap"))
    g = glossary.load(project_dir)

    novel_info = project.load_novel_info(project_dir)
    style_profile = novel_info.get("style_profile")
    style_profile = style_profile if isinstance(style_profile, dict) else {}
    novel_background = str(
        novel_info.get("background") or style_profile.get("background") or ""
    ).strip()

    try:
        recap_state = story.load_state(project_dir)
    except Exception as exc:
        print(f"[warn] story_state.json unloadable ({exc}) - runs without recap")
        recap_state = {}

    history = tn.load_history(project_dir)
    history_before = json.dumps(history, sort_keys=True, ensure_ascii=False)

    scanned = 0
    changed = 0
    migrated = 0
    notes_before = 0
    notes_after = 0
    failed: list[str] = []
    skipped: list[str] = []

    eligible: list[tuple[dict, str]] = []
    for file in files:
        entry = project.find_entry(manifest, file)
        if entry is None:
            print(f"[warn] {file}: no manifest entry")
            skipped.append(file)
            continue
        status = entry.get("status")
        if status != "translated":
            print(f"[warn] {file}: not translated (status: {status}) - skipped")
            skipped.append(file)
            continue
        if not (paths["translated"] / file).is_file():
            print(f"[warn] translated/{file} listed as translated but missing")
            skipped.append(file)
            continue
        if not (paths["source"] / file).is_file():
            print(f"[warn] source chapter missing: {file}")
            skipped.append(file)
            continue
        eligible.append((entry, file))
    eligible.sort(key=lambda pair: int(pair[0].get("order", 0)))

    for entry, file in eligible:
        translated_path = paths["translated"] / file
        source_path = paths["source"] / file
        chapter_order = int(entry.get("order", 0))
        scanned += 1

        try:
            _fm, body = project.read_chapter(translated_path)
            fm_s, src_body = project.read_chapter(source_path)
        except (ValueError, OSError) as exc:
            print(f"[tn] {file}: [warn] cannot read chapter - skipped: {exc}")
            failed.append(file)
            continue
        clean_body, baked = tn.strip_marked_notes(body)
        body_lines = clean_body.split("\n")
        did_migrate = bool(baked) or clean_body != body
        baseline = baked if did_migrate else tn.load_notes(project_dir, file)

        source_lines, _dropped = project.drop_leading_chapter_title(
            src_body.split("\n"), fm_s
        )

        glossary_str = glossary.render_contextual(
            glossary.contextual(g, "\n".join(source_lines), glossary_cap)
        )

        recap_part = _recap_part(recap_state, manifest, file)
        chapter_background = templates.background_section(novel_background, recap_part)

        try:
            do_chat = chat if chat is not None else default_chat_for(file)
            prompt = fill(
                tpl,
                {
                    "source_lang": templates._lang_name(cfg.get("source_lang", "")),
                    "target_lang": templates._lang_name(cfg.get("target_lang", "")),
                    "source_lines": json.dumps(source_lines, ensure_ascii=False),
                    "translation_lines": json.dumps(body_lines, ensure_ascii=False),
                    "background_section": chapter_background,
                    "glossary": glossary_str,
                    "max_notes": max_notes,
                },
                "tn_generate.md",
            )
            resp = do_chat(prompt)
            data = llm_extract.extract_json(resp)
            raw_notes = data.get("notes") if isinstance(data, dict) else None
            if not isinstance(raw_notes, list):
                raise ValueError("expected a 'notes' array")
        except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
            raise
        except Exception as exc:
            print(f"[tn] {file}: [warn] note generation failed - keeping existing notes: {exc}")
            failed.append(file)
            continue

        history_in = history
        kept, history, warnings, dropped = tn.process(
            raw_notes, len(body_lines), chapter_order, history, gap, keep_low,
            max_notes=max_notes,
        )
        for warning in warnings:
            print(f"[tn] {file}: [warn] {warning}")
        if not kept and baseline:
            history = history_in
            print(
                f"{prefix}[tn] {file}: annotator returned 0 notes for a "
                f"chapter with {len(baseline)} note(s) - keeping existing sidecar"
            )
            failed.append(file)
            continue
        if not dry_run:
            if did_migrate:
                raw = translated_path.read_text(encoding="utf-8-sig")
                head, _tail = replace._split_frontmatter(raw)
                out = (head + "\n\n" if head else "") + clean_body.rstrip("\n") + "\n"
                project.atomic_write_text(translated_path, out, newline="\n")
            tn.save_history(project_dir, history)
            kept = tn.save_notes(project_dir, file, body_lines, kept)
            tn.save_dropped(project_dir, file, dropped)
        if did_migrate:
            migrated += 1
            print(f"{prefix}[tn] {file}: migrated baked-in notes to sidecar ({len(baked)})")

        before_terms = [str(note.get("term", "")).strip() for note in baseline]
        after_terms = [str(note.get("term", "")).strip() for note in kept]
        bits = []
        added = [term for term in after_terms if term not in before_terms]
        removed_terms = [term for term in before_terms if term not in after_terms]
        if added:
            bits.append(f"+{', '.join(added)}")
        if removed_terms:
            bits.append(f"-{', '.join(removed_terms)}")
        diff = f" ({'; '.join(bits)})" if bits else ""
        if did_migrate or _note_signatures(baseline) != _note_signatures(kept):
            changed += 1
        notes_before += len(baseline)
        notes_after += len(kept)
        print(f"{prefix}[tn] {file}: {len(baseline)} before -> {len(kept)} after{diff}")

    if not dry_run and (
        changed
        or history_before != json.dumps(history, sort_keys=True, ensure_ascii=False)
    ):
        vcs.commit(project_dir, "tn: re-check notes")
    return {
        "scanned": scanned,
        "changed": changed,
        "migrated": migrated,
        "notes_before": notes_before,
        "notes_after": notes_after,
        "failed": failed,
        "skipped": skipped,
        "dry_run": dry_run,
    }
