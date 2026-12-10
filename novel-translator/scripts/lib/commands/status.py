"""Project status command and the completeness / ignored-chapter reports
shared with the init and sync commands."""

from __future__ import annotations

import argparse
from pathlib import Path

from lib import config, project
from lib.commands import support
from lib.glossary import store as glossary
from lib.notes import tn
from lib.pipeline import state as state_mod
from lib.story import styles as styles_mod


def cmd_status(args: argparse.Namespace, project_dir: Path) -> int:
    manifest = support._load_manifest(project_dir)
    paths = project.paths(project_dir)
    discovered = {c.file for c in project.discover(project_dir)}
    manifest_files = {e.get("file") for e in manifest if e.get("file")}
    untracked = sorted(discovered - manifest_files)
    missing = sorted(manifest_files - discovered)
    if untracked:
        print(f"[warn] {len(untracked)} source file(s) not in manifest - run 'sync'")
    if missing:
        print(f"[warn] {len(missing)} manifest entry(ies) missing from source/ - run 'sync'")
    entries = sorted(manifest, key=lambda e: int(e.get("order", 0)))

    rows: list[tuple[str, str, str, str, str]] = []
    for entry in entries:
        state = state_mod.load_state(paths["draft"], entry["file"])
        attempts = "-" if state is None else str(state.get("attempt", 0))
        rows.append(
            (
                str(entry.get("order", "")),
                entry["file"],
                str(entry.get("status", "?")),
                attempts,
                str(entry.get("title") or ""),
            )
        )

    ow = max([len(r[0]) for r in rows] + [len("ORDER")])
    fw = max([len(r[1]) for r in rows] + [len("FILE")])
    sw = max([len(r[2]) for r in rows] + [len("STATUS")])
    aw = max([len(r[3]) for r in rows] + [len("ATT")])
    print(f"{'ORDER':>{ow}}  {'FILE':<{fw}}  {'STATUS':<{sw}}  {'ATT':>{aw}}  TITLE")
    for r in rows:
        print(f"{r[0]:>{ow}}  {r[1]:<{fw}}  {r[2]:<{sw}}  {r[3]:>{aw}}  {r[4]}")

    print()
    for status in project.STATUSES:
        count = sum(1 for e in manifest if e.get("status") == status)
        print(f"{status:>13}: {count}")
    try:
        g = glossary.load(project_dir)
        print(f"{'glossary':>13}: {len(g.get('terms', []))} terms")
    except (OSError, ValueError) as exc:
        print(f"{'glossary':>13}: [warn] unreadable ({exc})")
    history = tn.load_history(project_dir)
    print(f"{'tn_history':>13}: {len(history)} terms")

    if paths["novel_info"].is_file():
        novel_info = project.load_novel_info(project_dir)
        _style_summary, style_tier = styles_mod.resolve_style(project_dir, novel_info)
        if style_tier == "style_md":
            name = novel_info["style"] if isinstance(novel_info.get("style"), str) else "custom"
            print(f"{'style':>13}: {name} (style.md)")
        elif style_tier == "profile":
            print(f"{'style':>13}: auto profile")
        else:
            print(f"{'style':>13}: default fallback")

    if args.why:
        for entry in entries:
            if entry.get("status") != "needs-review":
                continue
            file = entry["file"]
            state = state_mod.load_state(paths["draft"], file)
            if state is None:
                print(f"\n{file} (attempt -):\n    (no state file)")
                continue
            print(f"\n{file} (attempt {state.get('attempt', 0)}):")
            feedback = state.get("feedback")
            recent = [
                fb for fb in (feedback if isinstance(feedback, list) else [])
                if isinstance(fb, str)
            ][-3:]
            if recent:
                for fb in recent:
                    print(f"    {fb[:200]}")
            else:
                print("    (no feedback)")
    return 0


def _report_completeness(project_dir: Path) -> None:
    """What the book is missing, and which chapters look cut short.

    The config is read leniently: a project with no config.json (or a
    broken one) still gets its completeness report, with the code
    defaults for the thresholds.
    """
    try:
        cfg = config.load_config(project_dir, support.SKILL_ROOT, require_base_url=False)
    except (support.CliError, ValueError, OSError):
        cfg = {}
    report = project.completeness_report(project_dir, cfg)
    project.write_completeness_report(project_dir, report)
    expected = report.get("expected")
    if expected:
        print(f"[ok] completeness: {report['present']} of {expected} chapter(s) "
              f"present (median {report['median_paragraphs']} paragraphs)")
    if report["missing_from_toc"]:
        print(f"[warn] completeness: {len(report['missing_from_toc'])} position(s) "
              f"the source's table of contents does not list: "
              f"{', '.join(str(n) for n in report['missing_from_toc'][:20])}"
              + (" ..." if len(report["missing_from_toc"]) > 20 else ""))
    if report["missing_from_project"]:
        print(f"[warn] completeness: {len(report['missing_from_project'])} position(s) "
              f"the source lists but the project does not hold: "
              f"{', '.join(str(n) for n in report['missing_from_project'][:20])}"
              + (" ..." if len(report["missing_from_project"]) > 20 else ""))
    for outlier in report["outliers"]:
        print(f"[warn] completeness: {outlier['chapter']} holds "
              f"{outlier['paragraphs']} paragraph(s) against the book's median "
              f"of {outlier['median']} - it looks cut short")


def _report_ignored_chapters(project_dir: Path) -> None:
    """Warn about source/ files that look like chapters but were not discovered.

    discovery() is deliberately silent about non-matching files -- source/
    legitimately holds more than chapters -- but a name like CHAPTER_0007.zh.md
    or CHAPTER_001.md (3-digit, no longer accepted) vanishing from the manifest
    is data loss with no signal. Every such file gets a [warn] naming it and the
    reason, plus the count, so an operator sees the gap without hand-counting
    the manifest against a table of contents."""
    ignored = project.ignored_chapters(project_dir)
    for name, reason in ignored:
        print(f"[warn] source/{name}: ignored - {reason} "
              "(rename to CHAPTER_NNNN.md - 4 digits)")
    if ignored:
        print(f"[warn] {len(ignored)} source file(s) look like chapters but "
              "were not added to the manifest")
