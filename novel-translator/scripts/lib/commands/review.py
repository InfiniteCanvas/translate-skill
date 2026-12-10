"""Advisory review commands: review glossary, review notes and review fix.

review fix spawns the report's machine-applicable findings as glossary
subcommands through scripts/translate.py; the scripts directory derives from
this file's own location (lib/commands/review.py, parents[2]).
"""

from __future__ import annotations

import argparse
import shlex
from pathlib import Path

from lib import config, vcs
from lib.commands import glossary as glossary_cmd, support
from lib.glossary import store as glossary
from lib.logs import logger
from lib.review import fix, glossary as review, notes as review_notes

_SCRIPTS_DIR = Path(__file__).resolve().parents[2]


def cmd_review_fix(args: argparse.Namespace, project_dir: Path) -> int:
    """Post-hoc fixer driver: parse the review report (config
    review_report_path) and run every machine-
    applicable finding as a glossary subcommand. Pure Python, no LLM calls.

    Two parser modes share the writer's vocabulary through
    review.command_for_finding():
      1. Explicit: - Command: bullets from a freshly-written report.
      2. Legacy synthesis: walk finding blocks when zero Command bullets exist
         (the project's pre-Step-2 reports).
    """
    if args.fix:
        raise support.CliError(
            "--fix applies to 'review glossary' only; not 'review fix'"
        )
    cfg = support._load_config_lenient(project_dir)
    report_name = (
        args.glossary if args.glossary is not None
        else (cfg or {}).get("review_report_path", config.DEFAULTS["review_report_path"])
    )
    report_path = Path(report_name)
    if not report_path.is_absolute():
        report_path = (project_dir / report_path).resolve()
    if not report_path.is_file():
        raise support.CliError(f"report not found: {report_path}")

    if not getattr(args, "stale_ok", False) and fix.report_is_stale(project_dir, report_path):
        print("[review fix] report is stale (glossary changed since generation) - regenerate with review glossary")
        return 1

    try:
        specs, findings_count = fix.parse_report(report_path)
    except fix.FixError as exc:
        raise support.CliError(str(exc)) from exc

    if args.dry_run:
        try:
            g = glossary.load(project_dir)
        except (OSError, ValueError):
            g = None
        n_skip = 0
        seen: set[tuple] = set()
        for i, spec in enumerate(specs, 1):
            f = spec.finding
            tag = f.get("kind", "?")
            src = f.get("source", "?")
            line = " ".join(shlex.quote(t) for t in spec.argv)
            if any(
                tok == "--project" or tok.startswith("--project=")
                for tok in spec.argv
            ):
                n_skip += 1
                print(f"[review fix] [{i}] SKIP (command overrides --project): {line}")
                continue
            reason = fix.static_skip_reason(spec.argv, g)
            keys = fix.conflict_keys(spec.argv, g)
            if reason is None and keys and not keys.isdisjoint(seen):
                n_skip += 1
                source = sorted(keys & seen)[0][1]
                print(f"[review fix] [{i}] SKIP (conflicting command for '{source}' (already queued)): {line}")
            elif reason is not None:
                n_skip += 1
                print(f"[review fix] [{i}] SKIP ({reason}): {line}")
            else:
                seen |= keys
                print(f"[review fix] [{i}] {tag} {src}: {line}")
        needs_decision = max(findings_count - (len(specs) - n_skip), 0)
        print(
            f"[review fix] dry-run: {len(specs)} command(s)"
            + (f", {n_skip} would be skipped (invalid or conflicting)" if n_skip else "")
            + f", {needs_decision} finding(s) need a decision"
        )
        return 0

    result = fix.run_commands(
        project_dir, _SCRIPTS_DIR / "translate.py", specs,
        exit_on_error=bool(args.exit_on_error),
    )
    applied = result["applied"]
    noop = result["noop"]
    failed = result["failed"]
    invalid = result["skipped_invalid"]
    conflict = result["skipped_conflict"]
    changed_chapters = result["changed_chapters"]
    needs_decision = max(findings_count - result["specs_run"], 0)

    logger.log_event(project_dir, {
        "event": "review_fix",
        "specs_run": result["specs_run"],
        "applied": applied,
        "noop": noop,
        "failed": failed,
        "skipped_invalid": invalid,
        "skipped_conflict": conflict,
        "changed_chapters": changed_chapters,
        "needs_decision": needs_decision,
    })

    print(
        f"[review fix] applied {applied} / no-op {noop} / failed {failed}"
        f" / skipped {invalid} / conflict {conflict} of {result['specs_run']} command(s); "
        f"{needs_decision} finding(s) need a decision"
    )

    if changed_chapters:
        support._maybe_autobuild(
            project_dir, support._load_config_lenient(project_dir),
            "review fix", True,
        )

    drift = 0
    if applied and not getattr(args, "dry_run", False):
        terms = fix.changed_sources(result["argv"])
        if terms:
            drift = glossary_cmd._run_cascade_verify(
                args, project_dir, support._load_config_lenient(project_dir) or config.DEFAULTS,
                terms, "review fix")

    if failed:
        return 1
    return drift


def cmd_review_notes(args: argparse.Namespace, project_dir: Path) -> int:
    """Advisory audit of EXISTING translator's notes (notes/<stem>.json):
    the deterministic misanchored tier (anchor re-resolution, no model) plus
    the reviewer-model tier judging whether each note earns its place.
    Always exits 0 on a completed run -- findings are advisory-only (hand
    edits to the sidecars), so there is no `--fix` and no exit-1-on-warns
    path here, unlike `review glossary`."""
    if args.fix:
        raise support.CliError("--fix applies to 'review glossary' only; not 'review notes'")
    cfg = support._load_config(project_dir)
    batch_size = int(args.batch_size) if args.batch_size is not None else None
    if batch_size is not None and batch_size < 1:
        raise support.CliError("--batch-size must be a positive integer")
    support._run_start(project_dir, cfg, None, "review", subject="notes",
               chapters=args.chapters)
    review_notes.review_notes(
        project_dir, cfg, chapters=args.chapters, batch_size=batch_size
    )
    vcs.commit(project_dir, "review: notes audit")
    support._run_end(project_dir, "review", "completed")
    return 0


def cmd_review(args: argparse.Namespace, project_dir: Path) -> int:

    rejected = {
        "glossary": ("chapters", "glossary", "dry_run", "exit_on_error",
                     "stale_ok", "no_verify", "strict"),
        "notes": ("glossary", "dry_run", "exit_on_error", "stale_ok",
                  "no_verify", "strict"),
        "fix": ("chapters", "batch_size"),
    }.get(args.subject, ())
    for dest in rejected:
        given = (
            getattr(args, dest, None) is not None
            if dest in ("chapters", "glossary", "batch_size")
            else bool(getattr(args, dest, False))
        )
        if given:
            raise support.CliError(
                f"--{dest.replace('_', '-')} does not apply to 'review {args.subject}'"
            )

    if args.subject == "fix":
        return cmd_review_fix(args, project_dir)
    if args.subject == "notes":
        return cmd_review_notes(args, project_dir)
    cfg = support._load_config(project_dir)
    batch_size = (
        int(args.batch_size) if args.batch_size is not None
        else config.get_number(cfg, "review_batch_size")
    )
    if batch_size < 1:
        raise support.CliError("--batch-size must be a positive integer")
    support._probe_glossary(project_dir)
    g = glossary.load(project_dir)
    support._run_start(project_dir, cfg, None, "review", subject="glossary",
               entries=len(g.get("terms", [])), batch_size=batch_size)
    if not g.get("terms"):
        print("[ok] glossary is empty - nothing to review")
        support._run_end(project_dir, "review", "completed")
        return 0

    terms = g.get("terms", [])
    n_batches = -(-len(terms) // batch_size)
    print(
        f"[glossary] review: {len(terms)} entries"
        + f" ({n_batches} model batch(es) of up to {batch_size})"
    )
    result = review.review_glossary(project_dir, cfg, batch_size)
    batches = result["batches"]
    translations = {
        str(e.get("source", "")): str(e.get("translation", "")) for e in g.get("terms", [])
    }
    findings = result["findings"]
    for f in findings:
        line = (
            f"[glossary] {f['severity']} '{f['source']}' -> "
            f"'{translations.get(f['source'], '?')}': {f['kind']} - {f['reason']}"
        )
        if f.get("suggestion"):
            line += f" (suggest: {f['suggestion']})"
        print(line)

    applied: list[dict] = []
    skipped: list[dict] = []
    if args.fix:
        fixes = review.apply_fixes(project_dir, findings)
        applied, skipped = fixes["applied"], fixes["skipped"]
        for a in applied:
            print(f"[glossary] fixed '{a['source']}': {a['field']} '{a['old']}' -> '{a['new']}'")
        for s in skipped:
            print(f"[glossary] warn fix skipped for '{s['source']}' ({s['field']}): {s['reason']}")

    outstanding = review.outstanding_filter(applied)

    warns = sum(1 for f in findings if f["severity"] == "warn" and outstanding(f))
    infos = sum(1 for f in findings if f["severity"] == "info" and outstanding(f))
    logger.log_event(project_dir, {
        "event": "glossary_review",
        "entries": result["entries"],
        "batches": batches,
        "batch_errors": result["batch_errors"],
        "findings": findings,
        "applied": applied,
        "skipped": skipped,
    })
    print(f"[glossary] review: {result['entries']} entries, {warns} warn / {infos} info findings")
    report_path = review.write_report(
        project_dir,
        findings=findings, terms=terms, applied=applied, skipped=skipped,
        ran_fix=bool(args.fix), batches=batches,
        batch_errors=result["batch_errors"], cfg=cfg,
    )
    print(f"[glossary] report: {report_path}")
    subject = "review: glossary audit"
    if args.fix and applied:
        subject += f" ({len(applied)} fix(es) applied)"
    vcs.commit(project_dir, subject)
    support._run_end(project_dir, "review", "completed" if not warns else "findings",
             {"findings": [warns]})
    if warns:
        support._fail(f"glossary review: {warns} finding(s) need attention")
        return 1
    print("[ok] glossary review complete")
    return 0
