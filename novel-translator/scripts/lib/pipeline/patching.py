"""Targeted patching of a FAITH rejection: target selection, read-only
context windows, prompt rendering, reply validation and splicing, and the
issue vocabularies the FAITH schema enums.
"""

from __future__ import annotations

import re
from typing import Any

from lib.llm import errors as llm_errors, extract as llm_extract
from lib.review import findings
from lib.pipeline import chunking, util


ISSUE_SEVERITIES = ("critical", "major", "minor")


ISSUE_CATEGORIES = ("omission", "distortion", "terminology", "register",
                    "untranslated", "alignment")


_PATCH_SEVERITIES = ("critical", "major")


_LINE_CITE_RE = re.compile(
    r"\blines?\s+(\d{1,6}(?:\s*(?:,|-|–|and|&|to|through|thru)\s*\d{1,6})*)",
    re.IGNORECASE)


_CITE_PART_RE = re.compile(r"(\d{1,6})(?:\s*(?:-|–|to|through|thru)\s*(\d{1,6}))?",
                           re.IGNORECASE)


_SPEECH_BULLET_RE = re.compile(r"^- lines? (\d+)(?:-(\d+))?:")


PATCH_ESCALATION_REASONS = ("malformed", "index_mismatch", "empty_line",
                            "unchanged", "error", "faith_error", "untargetable",
                            "whipsaw", "disabled", "exhausted", "validate")



def _norm_label(value: Any) -> str:
    """An issue's severity or category, compared case- and space-blind."""
    return str(value).strip().lower()



def _select_patch_targets(verdict: Any, src_lines: list[str], cfg: dict,
                          investigation: dict | None,
                          patch_attempts: int) -> list[int] | None:
    """The sorted 1-based source lines a FAITH rejection may be patched on,
    or None when the rejection must take the full-chapter retry.

    Pure: reads only its arguments and the config. None whenever patching is
    disabled (any of patch_max_fraction / patch_max_lines /
    patch_max_attempts <= 0) or this attempt's budget is spent; whenever the
    glossary investigation confirmed any over-bound term, whatever was done
    about it (patching against the same glossary is unsafe), or considered
    the chapter but hit errors, so over-binding was not ruled out; whenever
    `reasons` is present and not a list; whenever any issue object carries a
    severity outside ISSUE_SEVERITIES or a category outside ISSUE_CATEGORIES
    (both compared stripped and lower-cased); whenever the verdict has no
    critical/major issue; whenever an actionable issue is an "alignment"
    issue (a line-alignment defect moves text between lines, which a splice
    cannot repair); whenever an actionable issue is not anchored to a real,
    non-empty source line (a non-int or bool `line`, line 0, out of range,
    or an empty source line); whenever a reason cites no line, a line outside
    1..N, no line with a non-empty source, a non-empty line absent from every
    issue, or an empty line that does not lie between two of its cited
    non-empty lines (the reason is systemic -- an empty line inside a cited
    range is only a paragraph separator); and whenever the
    targets exceed patch_max_lines, the patch_max_fraction share of the
    non-empty source lines, or the translator's pack cap.

    A verdict with no `issues` key (a project's own faithfulness.md) has no
    targets. Items of `issues` that are not objects are ignored.
    """
    if chunking._patching_disabled(cfg):
        return None
    if patch_attempts >= int(util._cfg_value(cfg, "patch_max_attempts")):
        return None
    if investigation and investigation.get("contaminated_terms"):
        return None
    if investigation and investigation.get("errors") and investigation.get("considered"):
        return None
    if not isinstance(verdict, dict):
        return None
    if "reasons" in verdict and not isinstance(verdict["reasons"], list):
        return None
    issues = verdict.get("issues")
    if not isinstance(issues, list):
        return None
    objects = [item for item in issues if isinstance(item, dict)]
    for item in objects:
        if (_norm_label(item.get("severity")) not in ISSUE_SEVERITIES
                or _norm_label(item.get("category")) not in ISSUE_CATEGORIES):
            return None
    actionable = [item for item in objects
                  if _norm_label(item.get("severity")) in _PATCH_SEVERITIES]
    if not actionable:
        return None
    if any(_norm_label(item.get("category")) == "alignment" for item in actionable):
        return None
    n = len(src_lines)
    for item in actionable:
        line = item.get("line")
        if isinstance(line, bool) or not isinstance(line, int):
            return None
        if line < 1 or line > n or not src_lines[line - 1].strip():
            return None
    issue_lines = {item.get("line") for item in objects
                   if isinstance(item.get("line"), int)
                   and not isinstance(item.get("line"), bool)}
    for reason in verdict.get("reasons") or []:
        text = str(reason)
        if not text.strip():
            continue
        cited = chunking._cited_lines(text, n)
        if not cited:
            return None
        if any(c < 1 or c > n for c in cited):
            return None
        anchored = [c for c in cited if src_lines[c - 1].strip()]
        if not anchored or any(c not in issue_lines for c in anchored):
            return None
        lo, hi = min(anchored), max(anchored)
        if any(not lo < c < hi for c in cited if not src_lines[c - 1].strip()):
            return None
    targets = sorted({item["line"] for item in actionable})
    if not targets or len(targets) > int(util._cfg_value(cfg, "patch_max_lines")):
        return None
    non_empty = sum(1 for line in src_lines if line.strip())
    if non_empty <= 0 or len(targets) / non_empty > float(
            util._cfg_value(cfg, "patch_max_fraction")):
        return None
    if chunking._patch_output_estimate(src_lines, targets) > chunking._translator_pack_cap(cfg):
        return None
    return targets



def _build_patch_windows(src_lines: list[str], cur_lines: list[str],
                         targets: list[int], window: int
                         ) -> list[tuple[int, int]]:
    """The read-only context spans around the targets, 1-based and inclusive.

    Each target t extends left and right until that side includes `window`
    NON-EMPTY source lines, reaches the chapter edge, or spans 3 * `window`
    lines; empty lines met on the way are part of the span (they carry their
    own line numbers) but do not count toward the window, and the raw-line
    cap keeps a long run of empty lines from widening the prompt without
    bound. Spans merge when the next one starts at or before the previous
    end + 1, so touching and overlapping windows become one."""
    n = len(src_lines)
    w = max(0, int(window))
    reach = 3 * w
    spans: list[tuple[int, int]] = []
    for t in sorted(set(targets)):
        start, seen = t, 0
        while start > 1 and seen < w and t - start < reach:
            start -= 1
            if src_lines[start - 1].strip():
                seen += 1
        end, seen = t, 0
        while end < n and seen < w and end - t < reach:
            end += 1
            if src_lines[end - 1].strip():
                seen += 1
        if spans and start <= spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans



def _render_patch_windows(src_lines: list[str], cur_lines: list[str],
                          targets: list[int],
                          spans: list[tuple[int, int]]) -> str:
    """The {{windows_block}} of the PATCH prompt.

    Every line of every span shows its number, its source text and its
    current translation. A target line is marked [FIX] and its current text
    is labelled REJECTED; every other line is marked [CTX] and is read-only
    context."""
    wanted = set(targets)
    blocks: list[str] = []
    for start, end in spans:
        rows = [f"[Lines {start}-{end}]"]
        for i in range(start, end + 1):
            src = src_lines[i - 1]
            cur = cur_lines[i - 1] if i - 1 < len(cur_lines) else ""
            if i in wanted:
                rows.append(f"[FIX] i={i}\n  source: {src}\n  REJECTED: {cur}")
            else:
                rows.append(f"[CTX] i={i}\n  source: {src}\n  translation: {cur}")
        blocks.append("\n".join(rows))
    return "\n\n".join(blocks)



def _issue_text(issue: dict) -> str:
    """One issue as `Line N (severity/category): reason`."""
    return (f"Line {issue.get('line')} ({issue.get('severity')}/"
            f"{issue.get('category')}): {str(issue.get('reason') or '').strip()}")



def _issues_feedback(issues: Any) -> list[str]:
    """Feedback lines synthesized from a verdict's issues, for a rejection
    that gave issues but no reasons: the retry must never lose its
    diagnosis."""
    if not isinstance(issues, list):
        return []
    return [_issue_text(item) for item in issues if isinstance(item, dict)]



def _render_patch_issues(issues: list[dict], targets: list[int]) -> str:
    """The {{issues_block}} of the PATCH prompt: per target, in line order,
    every issue anchored to it as `Line N (severity/category): reason`."""
    out: list[str] = []
    for t in sorted(targets):
        for item in issues:
            if isinstance(item, dict) and item.get("line") == t:
                out.append(f"- {_issue_text(item)}")
    return "\n".join(out)



def _check_patch_response(resp: str, src_lines: list[str],
                          cur_lines: list[str], targets: list[int]
                          ) -> tuple[list[str] | None, str | None, str]:
    """Validate a PATCH reply and splice it into a copy of `cur_lines`.

    Returns (patched_lines, None, "") on success, else (None, reason,
    detail) with reason one of: "malformed" (unparseable, not
    {"lines": [{"i": int, "t": str}, ...]}, or a t holding a line break --
    one source line is one translated line), "index_mismatch" (the i set is
    not exactly the target set, duplicates included), "empty_line" (an
    empty t for a non-empty source line), "unchanged" (no target's text
    differs from the current line)."""
    try:
        data = llm_extract.extract_json(resp)
    except llm_errors.LLMError as exc:
        return None, "malformed", str(exc)
    got = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(got, list) or not all(
            isinstance(x, dict) and isinstance(x.get("i"), int)
            and not isinstance(x.get("i"), bool)
            and isinstance(x.get("t"), str) for x in got):
        return None, "malformed", 'expected {"lines": [{"i": <int>, "t": "<text>"}]}'
    broken = sorted(x["i"] for x in got if "\n" in x["t"] or "\r" in x["t"])
    if broken:
        return None, "malformed", ("line break inside t for line(s) "
                                   + ", ".join(map(str, broken)))
    indexes = [x["i"] for x in got]
    if len(indexes) != len(set(indexes)) or set(indexes) != set(targets):
        return None, "index_mismatch", (
            f"returned i {sorted(indexes)}, expected {sorted(targets)}")
    by_index = {x["i"]: x["t"] for x in got}
    empty = [t for t in targets
             if src_lines[t - 1].strip() and not by_index[t].strip()]
    if empty:
        return None, "empty_line", "empty t for line(s) " + ", ".join(map(str, empty))
    if all(by_index[t] == cur_lines[t - 1] for t in targets):
        return None, "unchanged", "no target line changed"
    patched = list(cur_lines)
    for t in targets:
        patched[t - 1] = by_index[t]
    return patched, None, ""



def _valid_patch_job(job: Any) -> bool:
    """Is `job` a pending PATCH job a resumed chapter can run?

    A state saved at PATCH without one cannot be patched; the caller re-runs
    FAITH on the saved draft instead, so an unverified draft can never fall
    through to GLOSSARY_EXPAND."""
    if not isinstance(job, dict):
        return False
    targets = job.get("targets")
    if not isinstance(targets, list) or not targets:
        return False
    if not all(isinstance(t, int) and not isinstance(t, bool) and t >= 1
               for t in targets):
        return False
    mark = job.get("feedback_mark")
    return (isinstance(job.get("issues"), list)
            and isinstance(mark, int) and not isinstance(mark, bool)
            and mark >= 0)



def _patch_speech_section(src_lines: list[str], targets: list[int]) -> str:
    """findings.speech_structure over the whole source, restricted to the
    speeches that contain a target line; "" when none does."""
    full = findings.speech_structure(src_lines, 1)
    if not full:
        return ""
    head, *bullets = full.split("\n")
    kept: list[str] = []
    for bullet in bullets:
        match = _SPEECH_BULLET_RE.match(bullet)
        if not match:
            continue
        lo = int(match.group(1))
        hi = int(match.group(2) or lo)
        if any(lo <= t <= hi for t in targets):
            kept.append(bullet)
    return "\n".join([head] + kept) if kept else ""
