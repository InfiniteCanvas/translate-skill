"""Shared CLI support: the usage-error type and [FAIL] printer, the skill
path anchors, the run-timeline open/close helpers, the config/manifest/
glossary/novel_info loaders, the post-edit epub auto-build, and the
interactive template-refresh prompt.

Every command module resolves these through this module object at call time
(support.X), so a test swapping support.SKILL_ROOT, support.TEMPLATES_SRC_DIR
or support._confirm_template_refresh intercepts the production lookup. The
path anchors derive from this file's own location (lib/commands/support.py,
parents[3] is the skill root), never from translate.SCRIPT_DIR, keeping
commands free of any import cycle back into the entry point.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from lib import config, project
from lib.ebook import epub
from lib.glossary import store as glossary
from lib.logs import dashboard, logger

SKILL_ROOT = Path(__file__).resolve().parents[3]
ASSETS_DIR = SKILL_ROOT / "assets"
CATALOGUES_DIR = ASSETS_DIR / "catalogues"
TEMPLATES_SRC_DIR = ASSETS_DIR / "templates"

MARK_STATUSES = ("translated", "pending", "needs-review")


class CliError(Exception):
    """Usage or setup error -> exit code 2."""


def _fail(message: str) -> None:
    print(f"[FAIL] {message}", file=sys.stderr)


def _run_start(project_dir: Path, cfg: dict, manifest: list[dict] | None,
               command: str, **extra) -> None:
    """Open the invocation's orchestration timeline and the project bucket's
    index.jsonl.

    Emitted from the cmd_ layer, not translate.main: main is a thin
    dispatcher with no config, manifest or results in scope. `ping` is
    excluded on purpose -- its probe bypasses llm.consensus.chat, so its run_end
    could only report fabricated zeros.
    """
    logger.log_event(project_dir, {
        "event": "run_start", "command": command,
        "argv": list(sys.argv[1:]),
        "provider_jobs": {job: [b.get("model") or "" for b in blocks]
                          for job, blocks in sorted(cfg.get("providers", {}).items())
                          if isinstance(blocks, list)},
        "manifest": ({"chapters": len(manifest),
                      "pending": sum(1 for e in manifest or []
                                     if e.get("status") == "pending")}
                     if manifest is not None else None),
        **extra,
    })
    logger.index_line(project_dir, None, "open", command=command)


def _run_end(project_dir: Path, command: str, outcome: str,
             results: dict | None = None) -> None:
    """Close the invocation's timeline. `results` is run_range's per-outcome
    chapter counts, present only for translate/retry; calls and tokens come
    from the logger's counters, which accumulate before gating.

    Also refreshes the project-wide HTML dashboard. It runs AFTER
    run_range's scheduler.finalize(), so the epub state it reads is settled,
    and it is metadata-only and bounded (~8 KB of index files in, ~30 KB of
    HTML out). See logs.dashboard.refresh for why this path does not use
    project.atomic_write_text's 6.3s retry ladder."""
    stats = logger.take_run_stats(project_dir)
    logger.log_event(project_dir, {
        "event": "run_end", "command": command, "outcome": outcome,
        "chapters": ({k: len(v) for k, v in results.items() if v}
                     if results is not None else None),
        "calls": stats["calls"], "tokens": stats["tokens"],
        "elapsed_s": stats["elapsed_s"],
    })
    logger.index_line(project_dir, None, "close", outcome=outcome)
    dashboard.refresh(project_dir)


def _load_config(project_dir: Path) -> dict:
    try:
        return config.load_config(project_dir, SKILL_ROOT)
    except FileNotFoundError as exc:
        raise CliError(f"{project_dir / 'config.json'} not found - run 'init' first") from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read config.json: {exc}") from exc


def _load_manifest(project_dir: Path) -> list[dict]:
    try:
        return project.load_manifest(project_dir)
    except FileNotFoundError as exc:
        raise CliError(f"manifest not found in {project_dir} - run 'init' first") from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read manifest: {exc}") from exc


def _probe_glossary(project_dir: Path) -> None:
    """Fail fast (CliError, exit 2) when glossary.json is unreadable/corrupt,
    instead of letting every chapter in a batch crash mid-run."""
    try:
        glossary.load(project_dir)
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read {project_dir / 'glossary.json'}: {exc}") from exc


def _load_config_lenient(project_dir: Path) -> dict | None:
    """Config for the upkeep commands that must also work on a project with no
    config.json at all, and for the epub auto-build they trigger (None skips
    the build with a warning).

    ONLY an absent file is tolerated, because only an absent file is a normal
    state here: the file-only commands (`review fix`, `util replace`,
    `glossary replace|search|count`) read chapters and glossary.json and fall
    back to config.DEFAULTS for the one threshold each wants. A config that is
    PRESENT but malformed, or that resolves no provider endpoint, is a setup
    error exactly as it is for every strict command -- swallowing it would run
    the command against defaults the user never asked for while their overlay
    sits broken on disk, so it is raised as CliError ([FAIL], exit 2)."""
    try:
        return config.load_config(project_dir, SKILL_ROOT)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read config.json: {exc}") from exc


def _load_config_for_migrate(project_dir: Path) -> dict:
    """cmd_migrate's pre-flight read: strict about a missing or malformed
    config.json, silent about an unresolved endpoint.

    `migrate` is the documented repair for a project whose config no longer
    resolves one -- v016 strips the retired default endpoint, and an
    overlay-only project resolves its endpoint in a layer a migration
    deliberately does not read. No step makes a provider call, so demanding an
    endpoint here would make the repair unreachable in exactly the state it
    exists to fix. Every other refusal (no config.json, unparseable JSON, a
    malformed providers block) still stops the run before a step runs."""
    try:
        return config.load_config(project_dir, SKILL_ROOT, require_base_url=False)
    except FileNotFoundError as exc:
        raise CliError(
            f"{project_dir / 'config.json'} not found - run 'init' first") from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read config.json: {exc}") from exc


def _maybe_autobuild(project_dir: Path, cfg: dict | None, reason: str, changed: bool) -> None:
    """One synchronous epub rebuild after in-place chapter edits, honoring
    auto_build_epub -- same 'export/ always current' philosophy as the
    translate-time auto-build. Build problems warn and never fail a replace."""
    if not changed:
        return
    if cfg is None:
        print("[warn] config.json not readable - skipping auto epub build")
        return
    if not cfg.get("auto_build_epub", True):
        return
    paths = project.paths(project_dir)
    if not paths["novel_info"].is_file():
        print("[warn] auto epub build skipped - novel_info.json not found")
        return
    try:
        novel_info = json.loads(paths["novel_info"].read_text(encoding="utf-8-sig"))
        epub_path, ok, _output = epub.build(project_dir, novel_info, cfg, False)
        if ok is None:
            print("[warn] epub auto-build could not run (epubcheck unavailable) - skipping validation")
        elif ok:
            print(f"[epub-auto] build ok (after {reason}): {epub_path}")
        else:
            print(f"[warn] epub auto-build failed validation: {epub_path}")
    except Exception as exc:
        print(f"[warn] epub auto-build failed: {type(exc).__name__}: {exc}")


def _load_novel_info(project_dir: Path) -> dict:
    """Strict novel_info.json read for commands that rewrite or build from it
    (profile, build-epub): missing file or a corrupt JSON body is a setup
    error (exit 2), never a mid-command traceback. cmd_status deliberately
    stays lenient ({}) so chapter status remains visible when this file dies."""
    paths = project.paths(project_dir)
    if not paths["novel_info"].is_file():
        raise CliError(f"{paths['novel_info']} not found - run 'init' first")
    try:
        return json.loads(paths["novel_info"].read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise CliError(f"novel_info.json is corrupt: {exc}") from exc


def _confirm_template_refresh(question: str) -> bool:
    """Interactive y/N prompt for overwriting a user-customized template.
    The caller (cmd_migrate) has already established that stdin is a TTY.
    y/yes refreshes; n/no or a bare Enter keeps the user's version (default
    No); unknown input re-asks. EOF counts as No; KeyboardInterrupt
    propagates (main() maps it to exit 130)."""
    while True:
        try:
            answer = input(f"{question} [y/N] ").strip().lower()
        except EOFError:
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no", ""):
            return False
        print("please answer y or n")
