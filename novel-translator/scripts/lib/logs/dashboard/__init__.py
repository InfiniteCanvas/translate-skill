"""report.html: the project-wide graphical face of every trace log.

logs.report answers "what happened to THIS chapter". This package answers
"what happened to this project" -- where the wall-clock went, where the tokens
went, which chapters failed, and which model served which job -- in one
self-contained page at ``logs/report.html``.

Three writers, by design:

  _run_end calls refresh() on the happy path, so the page is never stale after
    a translate/retry/tn/review/profile run.

  translate logs --html calls write_dashboard() on demand. That is the
    INVESTIGATIVE path: main() hard-exits on KeyboardInterrupt with a fan-out
    live, so an interrupted run never reaches _run_end and its chapters'
    index close lines would otherwise sit unrendered -- exactly when someone
    wants to look.

  Both go through the same collect() -> render() -> write path.

TWO artifacts come out of one collect(): the page at ``logs/report.html`` and
the data at ``logs/report.json``. They cannot disagree because there is one
collection pass, and the JSON is the contract tests assert against and the
input a future visualisation would read. The page's CSS and JS live as real
files in ``assets/dashboard/`` and are inlined by render(), so the page stays
one portable file that survives being archived or emailed on its own.

Inherits logs.report's never-raise contract: any failure prints one [warn] and
leaves the previous page in place.

This module is the write side (_write_page, _write_json, write_dashboard,
refresh); collection lives in collect.py, page assembly in render.py.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from lib import project
from lib.logs.dashboard import collect, render


def _write_page(path: Path, text: str) -> None:
    """Atomic replace with a SHORT retry, on purpose diverging from
    project.atomic_write_text.

    atomic_write_text retries os.replace seven times with 0.1s..3.2s backoff
    (~6.3s total, project.py:166-173) because the pipeline's real destinations
    are chapter files an epub child may be reading. This page is different: the
    dashboard is a derived artifact, and the common cause of a held destination
    is someone VIEWING report.html in a browser. Blocking a finished translate
    run for six seconds and then printing [warn] is the wrong trade, so this
    path gets three short attempts (~0.3s) and gives up quietly.

    Still atomic and still non-destructive: the temp file is only replaced into
    place, so a failure leaves the previous good page exactly as it was.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        for attempt in range(3):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.1 * (attempt + 1))
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _write_json(path: Path, data: dict) -> None:
    """collect()'s output as a diffable, testable artifact.

    logs/report.json is the DATA contract behind report.html: the same dict,
    keyed the same way, so a diff between two runs shows what the page would
    have changed about. default=str covers the handful of values that are not
    JSON-native (a Path, a datetime) rather than losing the whole report to a
    TypeError; newline="\\n" keeps the bytes identical on every platform.
    """
    project.atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n",
        newline="\n")


def write_dashboard(project_dir: Path) -> Path | None:
    """Write logs/report.html AND logs/report.json. Returns the page path, or
    None if nothing could be written. Never raises -- a dashboard bug can never
    take a run down or destroy the page it meant to refresh.

    Both artifacts are derived from ONE collect(), so they can never disagree.
    The JSON is written AFTER the page and in its own try: the page is what the
    caller reports on, and a report.json that could not be written must not turn
    a good page into a "[warn] not written".

    There is no io/--html-io argument any more. Embedding every body of every
    chapter's latest run measures ~36 ms against a 981 s chapter, so a second
    mode bought nothing; and the byte cap it replaced deleted 84 of 131 bodies,
    oldest run first, which is what made the page look like it was missing logs.
    """
    try:
        data = collect.collect(project_dir)
        path = Path(project_dir) / "logs" / collect.REPORT_NAME
        _write_page(path, render.render(data))
    except Exception as exc:
        print(f"[warn] html dashboard not written: {type(exc).__name__}: {exc}")
        return None
    try:
        _write_json(path.with_name(collect.REPORT_JSON_NAME), data)
    except Exception as exc:
        print(f"[warn] html dashboard data not written: "
              f"{type(exc).__name__}: {exc}")
    return path


def refresh(project_dir: Path) -> None:
    """The automatic writer _run_end calls. Silent on success, one [warn] on
    failure -- same contract as write_run_report."""
    write_dashboard(project_dir)
