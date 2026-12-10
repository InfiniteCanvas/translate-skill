"""Translation-run commands: translate, retry and mark."""

from __future__ import annotations

import argparse
from pathlib import Path

from lib import project, vcs
from lib.commands import support
from lib.notes import tn
from lib.pipeline import chapter, util


def cmd_translate(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = support._load_config(project_dir)
    manifest = support._load_manifest(project_dir)
    support._probe_glossary(project_dir)
    force = bool(args.force)
    support._run_start(project_dir, cfg, manifest, "translate", force=force)

    if args.next is not None:
        if args.next < 1:
            raise support.CliError("--next must be a positive integer")
        ordered = sorted(manifest, key=lambda e: int(e.get("order", 0)))
        if force:
            pool = [e["file"] for e in ordered]
        else:
            pool = [e["file"] for e in ordered if e.get("status") in ("pending", "in-progress")]
        files = pool[: args.next]
        if not files:
            print("[ok] nothing to translate (no pending or in-progress chapters; needs-review chapters require 'retry')")
            return 0
    else:
        files = util.parse_range(args.chapters, manifest)

    print(f"[init] translating {len(files)} chapter(s)" + (" (force)" if force else ""))
    results = chapter.run_range(project_dir, files, cfg, force=force,
                                verify_on_faith=not bool(getattr(args, "no_verify", False)))
    support._run_end(project_dir, "translate", "completed", results)

    print()
    print(
        f"[ok] translated: {len(results['translated'])}  "
        f"needs-review: {len(results['needs-review'])}  "
        f"skipped: {len(results['skipped'])}"
    )
    if results["needs-review"]:
        support._fail("chapters need review: " + ", ".join(results["needs-review"]))
        return 1
    return 0


def cmd_retry(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = support._load_config(project_dir)
    manifest = support._load_manifest(project_dir)
    support._probe_glossary(project_dir)
    support._run_start(project_dir, cfg, manifest, "retry", failed=bool(args.failed))
    if args.failed:
        files = [
            e["file"]
            for e in sorted(manifest, key=lambda e: int(e.get("order", 0)))
            if e.get("status") == "needs-review"
        ]
        if not files:
            print("[ok] no needs-review chapters to retry")
            return 0
    else:
        files = util.parse_range(args.chapters, manifest)
    paths = project.paths(project_dir)

    def clear_one(file: str) -> None:
        """Clear ONE chapter's artifacts immediately before it runs.

        Deliberately not a batch loop before run_range: an abort (Ctrl-C, or
        an LLMExhausted provider outage) must not erase the artifacts of
        chapters the batch never reached. run_chapter reloads the manifest
        after this callback, so the pending status is what it sees."""
        stem = Path(file).stem
        for artifact in (f"{stem}.state.json", f"{stem}.md", f"{stem}.lines.json"):
            (paths["draft"] / artifact).unlink(missing_ok=True)
        (paths["translated"] / file).unlink(missing_ok=True)
        (tn.notes_path(project_dir, file)).unlink(missing_ok=True)
        (tn.dropped_path(project_dir, file)).unlink(missing_ok=True)
        manifest_now = project.load_manifest(project_dir)
        project.set_status(manifest_now, file, "pending")
        project.save_manifest(project_dir, manifest_now)
        print(f"[init] {file}: cleared artifacts, status pending")

    results = chapter.run_range(project_dir, files, cfg, force=False,
                                verify_on_faith=not bool(getattr(args, "no_verify", False)),
                                prepare=clear_one)
    support._run_end(project_dir, "retry", "completed", results)

    print()
    print(
        f"[ok] translated: {len(results['translated'])}  "
        f"needs-review: {len(results['needs-review'])}  "
        f"skipped: {len(results['skipped'])}"
    )
    if results["needs-review"]:
        support._fail("chapters need review: " + ", ".join(results["needs-review"]))
        return 1
    return 0


def cmd_mark(args: argparse.Namespace, project_dir: Path) -> int:
    manifest = support._load_manifest(project_dir)
    files = util.parse_range(args.chapters, manifest)
    paths = project.paths(project_dir)

    if args.status == "translated":
        missing = [f for f in files if not (paths["translated"] / f).is_file()]
        if missing:
            raise support.CliError(
                "cannot mark translated, missing output file(s): "
                + ", ".join(f"translated/{f}" for f in missing)
            )

    for file in files:
        project.set_status(manifest, file, args.status)
        print(f"[ok] {file} -> {args.status}")
    project.save_manifest(project_dir, manifest)
    vcs.commit(project_dir, "mark: " + ", ".join(f"{f} -> {args.status}" for f in files))
    return 0
