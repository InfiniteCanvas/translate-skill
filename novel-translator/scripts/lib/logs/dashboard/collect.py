"""collect(): one read-only pass assembling every trace log into one dict.

The SPINE is the chapter ``index.jsonl`` close lines, not tier 1. Tier 1 is
pruned to ``log_llm_keep_runs`` per project, so a long-lived project can have
NONE of it -- which is exactly the case of the sample project this was built
against, where ``logs/run-*.jsonl`` is empty while every chapter's index is
full. Tier 1 is therefore an optional ENRICHMENT: it adds per-stage durations,
gate verdicts and the per-call table when present, and its absence is stated in
the page rather than rendered as zero-width bars. See PLAN-2026-10-08 §2.2.

Cost control: the spine is ~8 KB of index files. The tier-2 buckets are
megabytes of prompt/response bodies; only each chapter's LATEST run file is
read, and the bodies ship uncapped in the page's JSON blob (see render).

The returned shape is the contract render() consumes and logs/report.json
serialises; they are written together and must change together.
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from lib import project
from lib.logs import logger, shared

REPORT_NAME = "report.html"
REPORT_JSON_NAME = "report.json"
INDEX_NAME = "index.jsonl"

DASHBOARD_DIR = (Path(__file__).resolve().parent.parent.parent.parent.parent
                 / "assets" / "dashboard")


_NUM_RE = re.compile(r"^CHAPTER_([0-9]{4})$")

_EPUB_HEAD_RE = re.compile(
    r"^=== epub build after (?P<file>.+?) \| (?P<ts>.+?) ===\s*$")

_PATH_RE = re.compile(r"(?:[A-Za-z]:)?[/\\](?:[\w.\-]+[/\\])+[\w.\-]*")

_OUTCOME_OK = {"translated", "completed", "ok"}
_OUTCOME_WARN = {"needs-review", "findings", "degraded"}
_OUTCOME_BAD = {"crashed", "failed", "error"}


def _rows(path: Path) -> Iterator[dict]:
    """Every parseable line of one JSONL file.

    A truncated final line is skipped, not raised: index.jsonl is the crash
    signal and a half-written line is what a killed run leaves behind, so
    refusing to read the file would hide exactly the evidence we want.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def _esc(value: Any) -> str:
    """HTML-escape for both text nodes and attribute values.

    quote=True matters: chapter ids, reasons and model names all land inside
    attributes here, and unescaped quotes would break the attribute out.
    """
    return html.escape("" if value is None else str(value), quote=True)


def _num(value: Any) -> int | float | None:
    """A number, or None. Never coerces a missing value to 0 -- a missing
    number must render as "unknown", not as a real measurement of zero."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _fmt_duration(seconds: Any) -> str:
    """Seconds as a compact human duration, or '-' when unknown."""
    value = _num(seconds)
    if value is None or value < 0:
        return "-"
    total = int(round(value))
    if total < 60:
        return f"{total}s"
    if total < 3600:
        return f"{total // 60}m {total % 60:02d}s"
    return f"{total // 3600}h {(total % 3600) // 60:02d}m"


def _fmt_count(value: Any) -> str:
    """A token/call count with thousands separators, or '-' when unknown."""
    value = _num(value)
    if value is None:
        return "-"
    return f"{int(value):,}"


def _sort_key(stem: str) -> tuple[int, int, str]:
    """Numeric order for real CHAPTER_NNNN stems; everything else after them,
    alphabetically. A total order, so sorting never raises and never drops a
    bucket -- a pre-migration project's logs still render."""
    match = _NUM_RE.match(stem)
    return (0, int(match.group(1)), "") if match else (1, 0, stem)


def _tier1(project_dir: Path) -> list[dict]:
    """Every retained root (tier 1) row. Empty when retention has removed all
    of them, which is a supported state, not an error."""
    rows: list[dict] = []
    try:
        files = sorted((project_dir / "logs").glob("run-*.jsonl"))
    except OSError:
        return []
    for path in files:
        rows.extend(_rows(path))
    return rows


def _chapter_buckets(project_dir: Path) -> list[tuple[str, Path]]:
    """(stem, bucket dir) for every chapter that has logs, numerically
    ordered. A directory with no index.jsonl still counts: tier-2 files can
    exist there and are the only record of the run."""
    base = project_dir / "logs" / "chapters"
    found: list[tuple[str, Path]] = []
    try:
        entries = [p for p in base.iterdir() if p.is_dir()]
    except OSError:
        return []
    for directory in entries:
        found.append((directory.name, directory))
    return sorted(found, key=lambda item: _sort_key(item[0]))


def _index_runs(bucket: Path) -> list[dict]:
    """One record per chapter-run, in the order the opens appear.

    Each open is paired with the close of the SAME run_id -- pairing on order
    alone would mislabel a run that crashed mid-append. An open with no close
    is the crash signal and is kept as an unclosed run, never discarded.
    """
    opens: dict[str, dict] = {}
    closes: dict[str, dict] = {}
    order: list[str] = []
    for row in _rows(bucket / INDEX_NAME):
        run_id = row.get("run_id")
        if not isinstance(run_id, str):
            continue
        phase = row.get("phase")
        if phase == "open":
            if run_id not in opens:
                order.append(run_id)
            opens[run_id] = row
        elif phase == "close":
            closes[run_id] = row
    runs: list[dict] = []
    for run_id in order:
        start = opens[run_id]
        end = closes.get(run_id)
        tokens = end.get("tokens") if end else None
        runs.append({
            "run_id": run_id,
            "command": start.get("command"),
            "started": start.get("ts"),
            "closed": end is not None,
            "outcome": (end or {}).get("outcome"),
            "attempts": (end or {}).get("attempts"),
            "stages": (end or {}).get("stages"),
            "calls": (end or {}).get("calls"),
            "tokens": tokens if isinstance(tokens, dict) else {},
            "elapsed_s": (end or {}).get("elapsed_s"),
            "run_file": (bucket / f"run-{run_id}.jsonl").is_file(),
        })
    return runs


def _stage_spans(tier1: list[dict], stem: str, run_id: str | None
                 ) -> list[dict]:
    """Stage begin/end pairs for one chapter, keyed on (stage, attempt, round).

    A stacked bar must account for every second the run spent, so a retried
    stage contributes one segment per attempt, and a stage re-run inside one
    attempt after a targeted patch (VALIDATE -> BALANCE -> FAITH again)
    contributes one segment per round. logs.report._stages keys the same way.
    An event written before rounds existed carries no `round` and reads as
    round 0, which is what every pass of that era was.

    `ended` is DERIVED, not read: pipeline's stage_exit emits
    {event, chapter, stage, phase, attempt, round, elapsed_s} and the end
    timestamp is the event's own `ts`, injected by logger.log_event. A begin
    with no end is a crash inside the stage and is kept, marked, never
    dropped.
    """
    order: list[tuple[str, Any, Any]] = []
    spans: dict[tuple[str, Any, Any], dict] = {}
    for row in tier1:
        if row.get("event") != "stage" or row.get("chapter") not in (
                stem, f"{stem}.md"):
            continue
        if run_id is not None and row.get("run_id") != run_id:
            continue
        key = (str(row.get("stage")), row.get("attempt"), row.get("round", 0))
        if key not in spans:
            order.append(key)
            spans[key] = {"stage": key[0], "attempt": key[1], "round": key[2],
                          "began": None, "elapsed_s": None, "ended": False}
        if row.get("phase") == "begin":
            spans[key]["began"] = row.get("ts")
        else:
            spans[key]["elapsed_s"] = row.get("elapsed_s")
            spans[key]["ended"] = True
    return [spans[key] for key in order]


def _gates(tier1: list[dict], stem: str) -> list[dict]:
    out: list[dict] = []
    for row in tier1:
        if row.get("event") != "gate" or row.get("chapter") not in (
                stem, f"{stem}.md"):
            continue
        reasons = row.get("reasons")
        out.append({"stage": row.get("stage"), "verdict": row.get("verdict"),
                    "round": row.get("round", 0),
                    "reasons": [str(r) for r in reasons]
                    if isinstance(reasons, list) else []})
    return out


_PATCH_EVENTS = {"patch_applied": "applied", "patch_resolved": "resolved",
                 "patch_escalated": "escalated"}


def _patches(tier1: list[dict], stem: str, run_id: str | None
             ) -> dict[str, int]:
    """{"applied": n, "resolved": n, "escalated": n}: the chapter's
    targeted-patch events, scoped like _stage_spans to the run the chapter
    reports on. `applied` counts patch calls spliced in; `resolved` and
    `escalated` count full attempts whose patching ended in a FAITH pass or
    in the full-chapter retry."""
    counts = {"applied": 0, "resolved": 0, "escalated": 0}
    for row in tier1:
        key = _PATCH_EVENTS.get(str(row.get("event")))
        if key is None:
            continue
        if row.get("chapter") not in (stem, f"{stem}.md"):
            continue
        if run_id is not None and row.get("run_id") != run_id:
            continue
        counts[key] += 1
    return counts


def _latest_run_file(bucket: Path, runs: list[dict]
                     ) -> tuple[Path | None, str]:
    """(file, how-it-was-chosen) for the ONE run this chapter reports on.

    MUST agree with what the ledger bar reports: ``collect`` treats
    ``runs[-1]`` -- the most recently OPENED run in index.jsonl -- as the
    chapter's latest run, and every figure, outcome and elapsed_s comes from
    that run's close line. The call ledger therefore reads that same run.

    An earlier draft of this module preferred the last CLOSE line, which is
    wrong: with log_chapter_keep_runs: 3 a closed older run's file coexists
    with a newer run's file, so preferring the close line picks the OLDER run
    and the page shows one run's bar beside another run's calls -- exactly the
    inconsistency this function exists to prevent.

    Falls back to the newest file on disk when that run has none (it opened,
    then died before writing a body), and to (None, "none") when the bucket
    holds no run file at all. run_id is ``YYYYMMDD-HHMMSS-cmd-pid``, so
    lexicographic file order is chronological; two runs in the same second tie
    -break on pid, which is exactly why the index outranks the filename.
    """
    files: list[Path] = []
    try:
        files = sorted(bucket.glob("run-*.jsonl"))
    except OSError:
        return None, "none"
    if runs:
        latest_id = runs[-1].get("run_id")
        if isinstance(latest_id, str):
            wanted = bucket / f"run-{latest_id}.jsonl"
            if wanted.is_file():
                return wanted, "index"
    if files:
        return files[-1], "newest-file (index run has no body)"
    return None, "none"


def _strip_fence(text: str) -> str:
    """Unwrap a ```json fenced block. Returns the input unchanged if it is not
    a fence.

    5 of the sample's 116 newest responses are fenced, and a plain
    ``json.loads`` on those raises -- silently degrading a whole glossary term
    set to raw text. Fence handling is therefore required, not cosmetic.
    """
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    parts = stripped.split("```")
    if len(parts) < 2:
        return stripped
    inner = parts[1]
    if inner[:4].lower() == "json":
        inner = inner[4:]
    return inner.strip()


def _parse_body(body: Any) -> tuple[Any, str]:
    """(parsed, how) -- ``how`` is the shape id from the registry below.

    Dispatch is on the PARSED KEY SET, never on ``job`` or ``consensus_for``.
    One job name runs several schemas (``glossary`` alone drives expand ->
    {terms}, merge -> a flat object, cleanup -> {decisions}), and
    ``consensus_for`` records only the job name, so neither can identify the
    task. The registry is data, and anything it does not match falls through to
    the generic renderer -- a schema added later must degrade to "readable",
    not to "raw text".
    """
    if not isinstance(body, str) or not body:
        return None, "text"
    try:
        parsed = json.loads(body)
    except ValueError:
        try:
            parsed = json.loads(_strip_fence(body))
        except ValueError:
            return None, "text"

    if isinstance(parsed, dict):
        keys = set(parsed)
        for required, shape in _SHAPE_REGISTRY:
            if required <= keys:
                return parsed, shape
        if keys == _MERGE_KEYS:
            return parsed, "merge"
    return parsed, "generic"


_SHAPE_REGISTRY: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset({"title", "lines"}), "lines"),
    (frozenset({"lines"}), "patch"),
    (frozenset({"terms"}), "terms"),
    (frozenset({"decisions"}), "cleanup"),
    (frozenset({"verdict", "reasons"}), "verdict"),
    (frozenset({"notes"}), "notes"),
    (frozenset({"recap"}), "recap"),
    (frozenset({"style_summary", "background"}), "profile"),
)
_MERGE_KEYS = frozenset({"source", "translation", "definition", "category"})


def _json_array_of_i_t(text: str) -> list | None:
    """The last balanced JSON array of ``{i, t}`` objects inside ``text``.

    A regex CANNOT do this: novel prose contains [, ], { and } inside the t
    strings, which desyncs any bracket-counting pattern -- the obvious
    ``\\[(?:\\{[^{}]*\\}|...)*\\]`` fails on 20/20 real translator prompts. So
    walk forward from each '[' with a counter that respects string literals and
    backslash escapes, accept the first balanced span that json.loads into a
    list of {i, t}, and keep the LAST one: the source block is the final array
    in the prompt.

    Deliberately marker-free. The array lives under ``### Source Data`` in
    assets/templates/translation.md, but keying on that heading is exactly what
    broke a first attempt (it also matches ``### Task`` at line 7, which grabs
    the wrong bracket, 30/30). Being independent of the template text means an
    edit that moves a heading cannot silently break this.
    """
    found: list | None = None
    total = len(text)
    for start, ch in enumerate(text):
        if ch != "[":
            continue
        depth = 0
        in_str = False
        esc = False
        for k in range(start, total):
            c = text[k]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    try:
                        candidate = json.loads(text[start:k + 1])
                    except ValueError:
                        break
                    if (isinstance(candidate, list) and candidate
                            and isinstance(candidate[0], dict)
                            and "i" in candidate[0] and "t" in candidate[0]):
                        found = candidate
                    break
    return found


def _collect_calls(project_dir: Path, chapters: list[dict]
                   ) -> tuple[list[dict], list[dict], list[str]]:
    """(calls, unpaired_events, warnings) from the LATEST run of every chapter.

    One authoritative pass, replacing the old _calls_from_tier2 /
    _collect_io pair. Those two disagreed: the first read files[-1] while the
    second walked EVERY retained file, so the index table described one run and
    the body list showed three (measured 116 vs 135 responses on the sample).
    The separate 200 KB cap then dropped 84 of 131 bodies, oldest-run-first,
    because it accumulated in ascending file order -- which is what made the
    page look like it was "missing" logs.

    Requests and responses are paired on ``call_id``. A call with a response
    and no request, or vice versa, is KEPT and flagged (``paired``), never
    discarded: both are real states a killed run leaves behind.

    ``unpaired_events`` collects ``result`` / ``chunk`` rows, which carry no
    call_id and are not calls (42 and 10 respectively in the sample).
    """
    calls: list[dict] = []
    unpaired: list[dict] = []
    warnings: list[str] = []
    for chapter in chapters:
        stem = chapter["stem"]
        bucket = logger.bucket_dir(project_dir, stem)
        path, basis = _latest_run_file(bucket, chapter.get("runs") or [])
        if path is None:
            chapter["call_source"] = basis
            continue
        chapter["call_source"] = basis
        requests: dict[str, dict] = {}
        responses: dict[str, dict] = {}
        order: list[str] = []
        seen: set[str] = set()
        for row in _rows(path):
            event = row.get("event")
            if event in ("llm_request", "llm_response"):
                raw_id = row.get("call_id")
                if isinstance(raw_id, str) and raw_id:
                    call_id = raw_id
                else:
                    call_id = f"~{event}:{row.get('ts') or ''}:{len(order)}"
                if event == "llm_request":
                    requests[call_id] = row
                else:
                    responses[call_id] = row
                if call_id not in seen:
                    seen.add(call_id)
                    order.append(call_id)
            elif event in ("result", "chunk", "feedback"):
                unpaired.append({
                    "stem": stem, "event": event,
                    "run_id": row.get("run_id"),
                    "kind": row.get("kind"),
                    "ts": row.get("ts"),
                    "detail": {k: v for k, v in row.items()
                               if k not in ("event", "run_id", "ts", "chapter",
                                            "call_id", "kind")},
                })
        for call_id in order:
            req = requests.get(call_id)
            resp = responses.get(call_id)
            src = resp if resp is not None else req
            if src is None:
                continue
            usage = src.get("usage") if resp is not None else None
            prompt_tok, completion_tok = shared._usage_tokens(usage)
            reasoning = None
            if isinstance(usage, dict):
                details = usage.get("completion_tokens_details")
                if isinstance(details, dict) and isinstance(
                        details.get("reasoning_tokens"), int):
                    reasoning = details["reasoning_tokens"]
            body = src.get("response")
            parsed, shape = _parse_body(body)

            prompt_text = None
            if req is not None:
                raw_prompt = req.get("prompt")
                if isinstance(raw_prompt, str):
                    prompt_text = raw_prompt
                elif isinstance(raw_prompt, list):
                    prompt_text = "\n".join(str(x) for x in raw_prompt)

            calls.append({
                "call_id": call_id,
                "run_id": src.get("run_id"),
                "chapter": stem,
                "job": src.get("job"),
                "model": src.get("model"),
                "url": src.get("url"),
                "candidate": src.get("candidate"),
                "candidates": src.get("candidates"),
                "consensus_for": src.get("consensus_for"),
                "ts": src.get("ts"),
                "elapsed_s": src.get("elapsed_s"),
                "finish_reason": src.get("finish_reason"),
                "error": bool(src.get("error")),
                "prompt_tok": prompt_tok,
                "completion_tok": completion_tok,
                "reasoning_tok": reasoning,
                "params": req.get("params") if req is not None else None,
                "prompt": prompt_text,
                "body": body if isinstance(body, str) else None,
                "parsed": parsed,
                "shape": shape,
                "paired": req is not None and resp is not None,
                "source_lines": (_json_array_of_i_t(prompt_text)
                                 if shape == "lines" and prompt_text else None),
            })
    missing = [c["stem"] for c in chapters
               if c.get("call_source") not in ("index",)
               and c.get("call_source") != "none" and not calls]
    if missing:
        warnings.append(
            f"{len(missing)} chapter bucket(s) fall back to the newest run file "
            f"on disk because their latest index run has no body: "
            f"{', '.join(missing[:6])}")
    return calls, unpaired, warnings


def _calls(tier1: list[dict], stem: str) -> list[dict]:
    """Tier 1's per-call rows -- the FALLBACK for a chapter whose tier-2 bucket
    has none, i.e. one written while `log_llm` was false (tier-2 body events
    are the only thing that gate removes, and `result`/`chunk`/`feedback` do
    not carry call metadata)."""
    out: list[dict] = []
    for row in tier1:
        if row.get("event") != "llm_call" or row.get("chapter") not in (
                stem, f"{stem}.md"):
            continue
        prompt, completion = shared._usage_tokens(row.get("usage"))
        candidate = row.get("candidate")
        label = (f"{candidate}/{row.get('candidates')}"
                 if candidate is not None else
                 (f"for {row.get('consensus_for')}"
                  if row.get("consensus_for") else None))
        out.append({
            "run_id": row.get("run_id"), "job": row.get("job"),
            "model": row.get("model"), "candidate": label,
            "prompt_tok": prompt, "completion_tok": completion,
            "elapsed_s": row.get("elapsed_s"),
            "finish_reason": row.get("finish_reason"),
            "error": bool(row.get("error")),
        })
    return out


def _degraded(tier1: list[dict], stem: str) -> list[dict]:
    return [{"where": r.get("where"), "reason": r.get("reason")}
            for r in tier1
            if r.get("event") == "degraded" and r.get("chapter") in (
                stem, f"{stem}.md")]


def _project_runs(project_dir: Path) -> list[dict]:
    """Run-level lifecycle from the project bucket's index."""
    opens: dict[str, dict] = {}
    order: list[str] = []
    closes: dict[str, dict] = {}
    for row in _rows(project_dir / "logs" / "project" / INDEX_NAME):
        run_id = row.get("run_id")
        if not isinstance(run_id, str):
            continue
        if row.get("phase") == "open":
            if run_id not in opens:
                order.append(run_id)
            opens[run_id] = row
        elif row.get("phase") == "close":
            closes[run_id] = row
    return [{"run_id": r, "command": opens[r].get("command"),
             "started": opens[r].get("ts"),
             "closed": r in closes,
             "outcome": closes.get(r, {}).get("outcome")}
            for r in order]


def _epub(project_dir: Path) -> tuple[dict[str, dict], int]:
    """Latest build per chapter, keyed on the case-folded STEM, plus the
    number of trailing lines skipped because a build was mid-write.

    Two measured facts force this shape (PLAN-2026-10-08 §2.3a):
      * the header carries a filename whose casing changed with v010 -- the
        sample log spans `Chapter_0001.md` and `CHAPTER_0012.md` -- so the
        join must be case-insensitive or every pre-migration build is orphaned;
      * a background build child appends to the file concurrently
        (autobuild.py:135-144), so a half-written final block is skipped and
        counted, never parsed.
    """
    path = project_dir / "logs" / "epub-build.log"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}, 0
    torn = 1 if text and not text.endswith("\n") else 0
    latest: dict[str, dict] = {}
    for entry in _epub_blocks(text.splitlines()):
        latest[entry["key"]] = entry
    return latest, torn


def _epub_blocks(lines: list[str]) -> Iterator[dict]:
    """One record per completed build block, in file order. A block with no
    [ok]/[warn]/[FAIL] marker never completes and is dropped by the caller."""
    current: dict | None = None
    for line in lines:
        head = _EPUB_HEAD_RE.match(line)
        if head:
            current = {"key": Path(head.group("file")).stem.casefold(),
                       "ts": head.group("ts"), "file": head.group("file"),
                       "ok": None, "detail": ""}
            continue
        if current is None:
            continue
        if current["ok"] is None:
            if "[ok]" in line:
                current["ok"] = True
            elif "[warn]" in line or "[FAIL]" in line:
                current["ok"] = False
                current["detail"] = _PATH_RE.sub("<path>", line.strip())[:200]
        if current["ok"] is not None:
            yield current
            current = None


def _meta(project_dir: Path) -> dict:
    """Masthead facts. Every field is optional -- a project with no
    novel_info.json still gets a page."""
    out: dict[str, Any] = {"title": None, "subtitle": None,
                           "source_lang": None, "target_lang": None}
    try:
        info = json.loads(
            (project_dir / "novel_info.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        info = None
    if isinstance(info, dict):
        out["title"] = info.get("title_translated") or info.get("title")
        out["subtitle"] = info.get("author")
        out["source_lang"] = info.get("source_lang")
        out["target_lang"] = info.get("target_lang")
    if not out["source_lang"] or not out["target_lang"]:
        raw = {}
        try:
            raw = json.loads(
                (project_dir / "config.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError):
            raw = {}
        out["source_lang"] = out["source_lang"] or raw.get("source_lang")
        out["target_lang"] = out["target_lang"] or raw.get("target_lang")
    return out


def collect(project_dir: Path) -> dict:
    """Assemble every log into one plain dict. Read-only, never raises.

    The returned shape is the contract render() consumes; the two are written
    together and must change together.
    """
    project_dir = Path(project_dir)
    tier1 = _tier1(project_dir)
    epub, torn = _epub(project_dir)
    try:
        manifest = project.load_manifest(project_dir)
    except (OSError, ValueError, TypeError):
        manifest = []
    if not isinstance(manifest, list):
        manifest = []
    manifest_numbers = {int(e.get("number", 0)) for e in manifest
                        if isinstance(e, dict)}

    chapters: list[dict] = []
    for stem, bucket in _chapter_buckets(project_dir):
        runs = _index_runs(bucket)
        latest = runs[-1] if runs else None
        latest_id = latest["run_id"] if latest else None
        match = _NUM_RE.match(stem)
        number = int(match.group(1)) if match else None
        entry = {
            "stem": stem,
            "number": number,
            "runs": runs,
            "outcome": (latest or {}).get("outcome"),
            "closed": bool(runs) and all(r["closed"] for r in runs),
            "elapsed_s": (latest or {}).get("elapsed_s"),
            "calls": (latest or {}).get("calls"),
            "tokens": (latest or {}).get("tokens") or {},
            "attempts": (latest or {}).get("attempts"),
            "stages": (latest or {}).get("stages"),
            "stage_spans": _stage_spans(tier1, stem, latest_id),
            "gates": _gates(tier1, stem),
            "patches": _patches(tier1, stem, latest_id),
            "degraded": _degraded(tier1, stem),
            "run_file": (latest or {}).get("run_file", False),
            "in_manifest": number in manifest_numbers if number is not None
            else False,
            "epub": epub.get(stem.casefold()),
        }
        chapters.append(entry)

    calls, unpaired_events, call_warnings = _collect_calls(project_dir, chapters)
    used_tier1_calls = False
    by_chapter: dict[str, list[dict]] = {}
    for call in calls:
        by_chapter.setdefault(str(call["chapter"]), []).append(call)
    for chapter in chapters:
        own = by_chapter.get(chapter["stem"])
        if own:
            chapter["calls_detail"] = own
        else:
            tier1_rows = _calls(tier1, chapter["stem"])
            chapter["calls_detail"] = tier1_rows
            used_tier1_calls = used_tier1_calls or bool(tier1_rows)

    call_tokens_by_job: dict[str, int] = {}
    tokens_by_model: dict[str, dict[str, int]] = {}
    calls_by_job: dict[str, int] = {}
    call_tokens = 0
    call_count = 0
    rows_to_roll = calls or [c for ch in chapters
                             for c in ch["calls_detail"]]
    for call in rows_to_roll:
        call_count += 1
        job = str(call.get("job") or "?")
        calls_by_job[job] = calls_by_job.get(job, 0) + 1
        used = int(call["prompt_tok"]) + int(call["completion_tok"])
        call_tokens_by_job[job] = call_tokens_by_job.get(job, 0) + used
        call_tokens += used
        model = str(call.get("model") or "?")
        tokens_by_model.setdefault(model, {})
        tokens_by_model[model][job] = tokens_by_model[model].get(job, 0) + used

    index_tokens_by_job: dict[str, int] = {}
    index_calls = 0
    index_tokens = 0
    for chapter in chapters:
        for run in chapter["runs"]:
            if not run["closed"]:
                continue
            if isinstance(run["calls"], int):
                index_calls += run["calls"]
            for job, used in (run["tokens"] or {}).items():
                if not isinstance(used, int):
                    continue
                index_tokens_by_job[str(job)] = (
                    index_tokens_by_job.get(str(job), 0) + used)
                index_tokens += used

    from_calls = call_count > 0
    tokens_by_job = call_tokens_by_job if from_calls else index_tokens_by_job
    total_calls = call_count if from_calls else index_calls
    total_tokens = call_tokens if from_calls else index_tokens
    call_source = ("per-call rows (tier 2)" if calls
                   else "per-call rows (tier 1)" if used_tier1_calls
                   else "index close lines")

    run_end_tokens = 0
    for row in tier1:
        if row.get("event") != "run_end":
            continue
        tokens = row.get("tokens")
        if isinstance(tokens, dict):
            run_end_tokens += sum(v for v in tokens.values()
                                  if isinstance(v, int))
    chapterless_tokens = (max(0, run_end_tokens - index_tokens)
                          if tier1 else None)

    outcomes: dict[str, int] = {}
    unclosed: list[str] = []
    seen_unclosed: set[str] = set()
    for chapter in chapters:
        outcome = chapter["outcome"] or "unknown"
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        for run in chapter["runs"]:
            if not run["closed"] and run["run_id"] not in seen_unclosed:
                seen_unclosed.add(run["run_id"])
                unclosed.append(f"{chapter['stem']} / {run['run_id']}")
    for run in _project_runs(project_dir):
        if not run["closed"] and run["run_id"] not in seen_unclosed:
            seen_unclosed.add(run["run_id"])
            unclosed.append(f"(no chapter) / {run['run_id']}")

    gaps: list[str] = []
    if not tier1:
        gaps.append(
            "orchestration tier unavailable - no logs/run-*.jsonl retained, so "
            "stage durations and gate verdicts are omitted. Per-chapter calls, "
            "the per-model split and every total below still come from the "
            "chapters' own tier-2 buckets and index.jsonl.")
        gaps.append(
            "spend OUTSIDE any chapter (profile / review / tn re-check) is "
            "recorded only in the orchestration tier and is NOT in any total "
            "on this page.")
    elif chapterless_tokens:
        gaps.append(
            f"{chapterless_tokens:,} tokens were spent outside any chapter "
            f"(profile / review / tn). Those invocations record nothing in a "
            f"chapter index, so they are excluded from the per-job bars and "
            f"shown separately under Health.")
    if not chapters:
        gaps.append("no chapter buckets under logs/chapters/ - nothing has "
                    "been translated in this project yet.")
    legacy = [c["stem"] for c in chapters if c["number"] is None]
    if legacy:
        gaps.append(f"{len(legacy)} bucket(s) predate the CHAPTER_NNNN naming "
                    f"and are listed last: {', '.join(legacy[:8])}")
    orphans = [c["stem"] for c in chapters if not c["in_manifest"]]
    if orphans:
        gaps.append(f"{len(orphans)} bucket(s) have no matching chapter in "
                    f"chapters.json: {', '.join(orphans[:8])}")
    if torn:
        gaps.append("epub-build.log ended mid-block (a build is running) - "
                    "that block was skipped.")
    if not (project_dir / "logs" / "epub-build.log").is_file():
        gaps.append("no epub-build.log - builds never ran, or "
                    "auto_build_epub is off.")

    elapsed = [c["elapsed_s"] for c in chapters
               if isinstance(c["elapsed_s"], (int, float))]
    patches = {key: sum(c["patches"][key] for c in chapters)
               for key in ("applied", "resolved", "escalated")}
    return {
        "meta": {**_meta(project_dir),
                 "generated_at": datetime.now(timezone.utc)
                 .astimezone().isoformat(timespec="seconds"),
                 "project_dir": str(project_dir)},
        "chapters": chapters,
        "runs": _project_runs(project_dir),
        "tokens_by_job": tokens_by_job,
        "tokens_by_model": tokens_by_model,
        "calls_by_job": calls_by_job,
        "total_calls": total_calls,
        "total_tokens": total_tokens,
        "token_source": call_source,
        "call_source": call_source,
        "elapsed_total": sum(elapsed) if elapsed else None,
        "elapsed_max": max(elapsed) if elapsed else None,
        "outcomes": outcomes,
        "patches": patches,
        "unclosed": unclosed,
        "chapterless_tokens": chapterless_tokens,
        "gaps": gaps + call_warnings,
        "calls": calls,
        "unpaired_events": unpaired_events,
        "bodies_available": sum(1 for c in calls if c["body"]),
        "has_tier1": bool(tier1),
    }
