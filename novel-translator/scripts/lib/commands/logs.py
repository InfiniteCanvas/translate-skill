"""Trace-log reader command (logs) and its run-selection / event-collection
helpers.

_log_jsonl stays domain-local: it returns a list of every parseable object in
a run file (strict UTF-8, truncated lines skipped), differing from
logs.dashboard.collect._rows (errors="replace", iterator) and
logs.report._read_jsonl (strict, iterator), so logs.shared does not unify them.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from lib.commands import support
from lib.logs import dashboard, logger, report
from lib.pipeline import util


def cmd_logs(args: argparse.Namespace, project_dir: Path) -> int:
    """Print a chapter's (or a run's) trace timeline from logs/.

    Bare `logs` prints the newest run's tier-1 timeline. With a SPEC the runs
    come from that chapter's own index, newest first.

    `--html` short-circuits all of that: the dashboard is a whole-project
    artifact assembled from every bucket, so it must not be gated on whether
    THIS invocation's event stream happens to be non-empty. Handled before the
    selection and the "no events" bail below, both of which read only the
    orchestration tier -- a project whose retention has emptied that tier would
    otherwise exit 1 having written nothing.
    """
    cfg = support._load_config(project_dir)
    if args.html:
        path = dashboard.write_dashboard(project_dir)
        if args.json:
            return 0 if path is not None else 1
        if path is not None:
            print(f"[ok] html: {path}")
        return 0 if path is not None else 1

    last = int(args.last)
    if last < 1:
        raise support.CliError("--last must be a positive integer")

    available = _known_run_ids(project_dir)
    if args.list:
        if not available:
            support._fail("no logs found for this project")
            return 1
        if args.json:
            for entry in available:
                print(json.dumps(entry, ensure_ascii=False))
        else:
            for entry in available:
                print(f"{entry['run_id']}  {entry['command'] or '-':<12} "
                      f"{entry['started'] or '-':<32} "
                      f"{entry['chapters']} chapter(s)")
        if not args.json:
            print(f"[ok] {len(available)} run(s)")
        return 0
    if args.run is not None:
        chosen = _select_run(available, args.run)
        run_ids = [chosen["run_id"]]
        stems: list[str] = []
    elif args.spec:
        manifest = support._load_manifest(project_dir)
        stems = [Path(f).stem for f in util.parse_range(args.spec, manifest)]
        run_ids = _chapter_run_ids(project_dir, stems)[:last]
    else:
        stems = []
        run_ids = [e["run_id"] for e in available][:last]

    if not run_ids:
        if args.spec:
            support._fail(f"no logs for spec: {args.spec} (valid chapters: "
                  f"{_chapter_range(stems)})")
        else:
            support._fail("no logs found for this project")
        return 1

    events = _collect_events(project_dir, stems, run_ids)
    if not events:
        support._fail(f"no logs for spec: {args.spec} (valid chapters: "
              f"{_chapter_range(stems)})")
        return 1

    include_io = (args.io if args.io is not None
                  else bool(cfg.get("log_prompt_bodies", True)))
    written = ([report.write_full_report(project_dir, stem, io=include_io)
                for stem in stems] if args.report else [])

    if args.json:
        for event in events:
            print(json.dumps(_printable(event, include_io), ensure_ascii=False))
    elif stems:
        for stem in stems:
            print(f"# {stem}")
            for event in events:
                if event.get("chapter") not in (stem, f"{stem}.md"):
                    continue
                print(_describe(event, include_io))
    else:
        for event in events:
            print(_describe(event, include_io))
    for path in written:
        if path is not None and not args.json:
            print(f"[ok] report: {path}")
    if args.json:
        return 0
    print(f"[ok] {len(run_ids)} run(s), {len(events)} event(s)")
    return 0


def _known_run_ids(project_dir: Path) -> list[dict]:
    """Every run this project has, newest first, scanning ALL THREE buckets
    and deduping on run_id.

    One run_id spans its tier-1 file, every chapter's tier-2 file and the
    project bucket, so selecting a run selects the whole run. A literal
    per-file listing would make every multi-chapter run look ambiguous.
    The root bucket has no index, so its metadata comes from the filename."""
    found: dict[str, dict] = {}

    def note(run_id: str, command: str, started: str | None,
             chapters: int | None) -> None:
        entry = found.setdefault(run_id, {
            "run_id": run_id, "command": command, "started": started,
            "chapters": chapters or 0})
        if started and (entry["started"] is None or started < entry["started"]):
            entry["started"] = started
        if entry["command"] in ("", command) and command:
            entry["command"] = command
        entry["chapters"] = max(entry["chapters"], chapters or 0)

    for path in sorted((project_dir / "logs").glob("run-*.jsonl")):
        run_id = path.name[len("run-"):-len(".jsonl")]
        rows = _log_jsonl(path)
        command = next((str(r.get("command")) for r in rows
                        if r.get("event") == "run_start" and r.get("command")), "")
        started = next((str(r.get("ts")) for r in rows if r.get("ts")), None)
        note(run_id, command, started, None)

    index = project_dir / "logs" / "project" / "index.jsonl"
    for row in _log_jsonl(index):
        run_id = row.get("run_id")
        if not isinstance(run_id, str):
            continue
        note(run_id, str(row.get("command") or ""), row.get("ts"),
             0 if row.get("phase") == "open" else None)

    chapters_dir = project_dir / "logs" / "chapters"
    if chapters_dir.is_dir():
        opens: dict[str, int] = {}
        starts: dict[str, str] = {}
        commands: dict[str, str] = {}
        for chapter_index in sorted(chapters_dir.glob("*/index.jsonl")):
            for row in _log_jsonl(chapter_index):
                run_id = row.get("run_id")
                if not isinstance(run_id, str):
                    continue
                if row.get("phase") != "open":
                    continue
                opens[run_id] = opens.get(run_id, 0) + 1
                starts.setdefault(run_id, str(row.get("ts") or ""))
                commands.setdefault(run_id, str(row.get("command") or ""))
        for run_id, count in opens.items():
            note(run_id, commands.get(run_id, ""), starts.get(run_id), count)

    return sorted(found.values(),
                  key=lambda e: (e["started"] or "", e["run_id"]), reverse=True)


def _select_run(available: list[dict], wanted: str) -> dict:
    """Exact run id, or a unique prefix. An unmatched or ambiguous value is a
    usage error that lists what is available -- a run id embeds a <pid> the
    user cannot know, so prefix matching has to be generous and precise."""
    exact = [e for e in available if e["run_id"] == wanted]
    if len(exact) == 1:
        return exact[0]
    matches = [e for e in available if e["run_id"].startswith(wanted)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise support.CliError(f"no run matches '{wanted}' - available: "
                       + (", ".join(e["run_id"] for e in available) or "(none)"))
    raise support.CliError(f"'{wanted}' matches {len(matches)} runs - use the full id: "
                   + ", ".join(e["run_id"] for e in matches))


def _chapter_run_ids(project_dir: Path, stems: list[str]) -> list[str]:
    """Run ids a set of chapters recorded, newest open first, with stale
    entries (index lines whose files retention has since removed) skipped.
    The project index is NOT included: it registers chapter-less runs."""
    found: dict[str, str] = {}
    for stem in stems:
        for row in _log_jsonl(logger.bucket_dir(project_dir, stem) / "index.jsonl"):
            if row.get("phase") != "open":
                continue
            run_id = row.get("run_id")
            if isinstance(run_id, str):
                found.setdefault(run_id, str(row.get("ts") or ""))
    ordered = sorted(found.items(), key=lambda kv: kv[1], reverse=True)
    return [run_id for run_id, _ in ordered
            if any((logger.bucket_dir(project_dir, stem) / f"run-{run_id}.jsonl").is_file()
                   for stem in stems)]


def _chapter_range(stems: list[str]) -> str:
    numbers = sorted(int(s.split("_")[1]) for s in stems if "_" in s)
    return f"{numbers[0]}-{numbers[-1]}" if numbers else "(none)"


def _collect_events(project_dir: Path, stems: list[str],
                    run_ids: list[str]) -> list[dict]:
    """Timeline rows for the requested chapters across the requested runs,
    newest file first, preserving the order within each file."""
    wanted = set(run_ids)
    paths: list[Path] = []
    for stem in stems or [None]:
        directory = logger.bucket_dir(project_dir, stem)
        for path in sorted(directory.glob("run-*.jsonl"), reverse=True):
            if path.name[len("run-"):-len(".jsonl")] in wanted:
                paths.append(path)
    if not stems:
        for path in sorted((project_dir / "logs").glob("run-*.jsonl"),
                           reverse=True):
            if path.name[len("run-"):-len(".jsonl")] in wanted:
                paths.append(path)
    events: list[dict] = []
    for path in paths:
        events.extend(_log_jsonl(path))
    return events


def _printable(event: dict, include_io: bool) -> dict:
    if include_io or event.get("event") not in ("llm_request", "llm_retry",
                                                "llm_response"):
        return event
    return {k: v for k, v in event.items() if k not in ("prompt", "response")}


def _describe(event: dict, include_io: bool) -> str:
    name = event.get("event", "?")
    chapter = event.get("chapter")
    prefix = f"{chapter} " if chapter else ""
    bits = [f"{prefix}{name}"]
    for key in ("stage", "phase", "outcome", "verdict", "job",
                "model", "finish_reason", "elapsed_s", "calls", "attempts",
                "attempt", "kind", "backoff_s", "error"):
        if key in event and event[key] is not None:
            bits.append(f"{key}={event[key]}")
    if include_io:
        for key in ("prompt", "response"):
            if isinstance(event.get(key), str):
                bits.append(f"{key}={event[key][:200]}")
    return "  ".join(bits)


def _log_jsonl(path: Path) -> list[dict]:
    """Every parseable object in one run file; a truncated line is skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    rows: list[dict] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows
