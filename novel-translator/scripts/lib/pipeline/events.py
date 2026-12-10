"""The chapter lifecycle's log events (chapter_start/chapter_end) and the
TN_DEDUP console summary line.
"""

from __future__ import annotations

from pathlib import Path

from lib.logs import logger
from lib.notes import tn



def _notes_report_line(tag: str, stem: str, kept: list[dict],
                       dropped: list[dict]) -> str:
    """TN_DEDUP summary line: kept notes broken down by category, drops by
    reason, and -- when anything was dropped -- a pointer to the
    notes/<stem>.dropped.json review artifact.

    Exact shapes: categories count non-zero entries in NOTE_CATEGORIES
    order ("wordplay 1, idiom 2, ..."; all-"other" keeps show "other K");
    a zero-kept chapter omits the parenthetical entirely. Drop reasons
    count in the fixed order low_threshold -> overflow -> invalid, labeled
    low-confidence / overflow / invalid ("3 low-confidence, 1 overflow").
    """
    counts = {category: 0 for category in tn.NOTE_CATEGORIES}
    for note in kept:
        category = note.get("category")
        counts[category if category in counts else "other"] += 1
    line = f"{tag} [ok] notes: {len(kept)} kept"
    if kept:
        line += " (" + ", ".join(
            f"{category} {count}"
            for category, count in counts.items() if count
        ) + ")"
    if dropped:
        labels = {"low_threshold": "low-confidence", "overflow": "overflow",
                  "invalid": "invalid"}
        reasons = {reason: 0 for reason in tn.DROP_REASONS}
        for entry in dropped:
            reason = entry.get("reason")
            if reason in reasons:
                reasons[reason] += 1
        line += (
            f"; {len(dropped)} dropped ("
            + ", ".join(
                f"{reasons[reason]} {labels[reason]}"
                for reason in tn.DROP_REASONS if reasons[reason]
            )
            + f") -> notes/{stem}.dropped.json"
        )
    return line



def _log_chapter_start(project_dir: Path, file: str, entry: dict,
                       force: bool, state: dict, lines: int) -> None:
    """Open the chapter's orchestration timeline, once the resume state and
    line count are known."""
    logger.log_event(project_dir, {
        "event": "chapter_start", "chapter": file,
        "number": int(entry.get("number", 0)),
        "lines": lines,
        "resume_stage": state.get("stage"),
        "resume_chunks": len(state.get("chunks") or []),
        "force": force,
    })



def _log_chapter_end(project_dir: Path, file: str, entry: dict, outcome: str,
                     state: dict, stages_run: list[str], attempts: int,
                     error: BaseException | None = None) -> None:
    """Close the chapter's timeline and index.jsonl, on the normal paths and
    on the crash path alike.

    calls/tokens/elapsed_s come from the logger's per-chapter counters, which
    accumulate before gating -- so they are non-zero even with
    log_orchestration off. A crash may have cut aggregation short; the index
    close line, not these numbers, is the reliable crash signal."""
    stats = logger.take_chapter_stats(project_dir, file)
    logger.log_event(project_dir, {
        "event": "chapter_end", "chapter": file,
        "number": int(entry.get("number", 0)),
        "outcome": outcome,
        "attempts": attempts,
        "stages_run": list(stages_run),
        "calls": stats["calls"],
        "tokens": stats["tokens"],
        "elapsed_s": stats["elapsed_s"],
        **({"error": f"{type(error).__name__}: {error}"} if error else {}),
    })
    logger.index_line(project_dir, file, "close", outcome=outcome,
                      attempts=attempts,
                      stages=len(stages_run), calls=stats["calls"],
                      tokens=stats["tokens"], elapsed_s=stats["elapsed_s"])
    from lib.logs import report
    report.write_run_report(project_dir, file,
                            int(entry.get("number", 0)),
                            logger.current_run_id(project_dir) or "")
