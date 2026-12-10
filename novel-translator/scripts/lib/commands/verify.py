"""Whole-book glossary-drift verification command (verify)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from lib import project
from lib.commands import glossary as glossary_cmd, support
from lib.glossary import verify as verify_mod
from lib.llm import errors as llm_errors
from lib.logs import logger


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
    cfg = support._load_config(project_dir)
    manifest = support._load_manifest(project_dir)
    out_path = Path(args.out) if args.out else Path("logs/verify.jsonl")
    if not out_path.is_absolute():
        out_path = project_dir / out_path
    support._run_start(project_dir, cfg, manifest, "verify", out=str(out_path))
    try:
        result = verify_mod.verify_project(project_dir, cfg)
    except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
        support._run_end(project_dir, "verify", "failed")
        raise

    glossary_cmd._flip_confirmed(project_dir, manifest, result["confirmed_chapters"])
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
    support._run_end(project_dir, "verify", "completed" if not result["confirmed_chapters"]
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
        support._fail(f"verify: {len(result['confirmed_chapters'])} chapter(s) confirmed "
              "glossary drift - flagged needs-review")
        return 1
    if result["errors"]:
        support._fail(f"verify: {len(result['errors'])} chapter(s) could not be checked")
        return 1
    print("[ok] verify: no confirmed glossary drift")
    return 0
