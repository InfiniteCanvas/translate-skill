"""Project lifecycle commands: init, sync, sync-config, seed and migrate,
plus the ingestion repair report they share.

Cross-module helpers resolve through their defining submodule objects at
call time: support for the loaders, path anchors and template prompt; status
for the completeness and ignored-chapter reports.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import migrations
from lib import characters, config, project, vcs
from lib.commands import status, support
from lib.ebook import cover
from lib.glossary import store as glossary
from lib.llm import errors as llm_errors
from lib.story import profile as profile_mod, styles as styles_mod


def cmd_init(args: argparse.Namespace, project_dir: Path) -> int:
    print(f"[init] initializing project: {project_dir}")
    paths = project.paths(project_dir)

    if paths["config"].exists() and not args.force:
        raise support.CliError(f"{paths['config']} already exists (use --force to reinitialize)")

    src_dir = paths["source"]
    if not src_dir.is_dir():
        raise support.CliError(f"source directory not found: {src_dir}")
    chapters = project.discover(project_dir)
    if not chapters:
        raise support.CliError(
            f"no source chapters found in {src_dir}: files must be named "
            "'CHAPTER_NNNN.md' (exactly 4 zero-padded digits), e.g. "
            "CHAPTER_0001.md"
        )
    print(f"[init] found {len(chapters)} source chapter(s)")

    style_name: str | None = None
    style_body: str | None = None
    if args.style != "auto":
        style_path = Path(args.style)
        if style_path.is_file():
            style_name = style_path.stem
            try:
                text = style_path.read_text(encoding="utf-8-sig")
            except (OSError, ValueError) as exc:
                raise support.CliError(f"cannot read style file {style_path}: {exc}") from exc
            _description, parsed_body = styles_mod.parse_style_file(text)
            if not parsed_body.strip():
                raise support.CliError(f"style file {style_path} has an empty body")
            style_body = parsed_body
        else:
            style_name = args.style
            try:
                style_body = styles_mod.load_style(project_dir, args.style)
            except styles_mod.StyleError as exc:
                raise support.CliError(str(exc)) from exc

    if not support.TEMPLATES_SRC_DIR.is_dir():
        raise support.CliError(f"skill templates not found: {support.TEMPLATES_SRC_DIR}")

    try:
        overlay = config.load_local_config(support.SKILL_ROOT)
    except ValueError as exc:
        raise support.CliError(
            f"cannot read {config.local_config_path(support.SKILL_ROOT)}: {exc}") from exc

    authored: dict[str, Any] = {
        "source_lang": args.source_lang,
        "target_lang": args.target_lang,
    }
    if args.api_base:
        authored["providers"] = {
            job: [{"base_url": args.api_base}] for job in config.PROVIDER_JOBS
            if job not in config.JOB_INHERITANCE
        }
    try:
        authored["version"] = migrations.current_version()
    except Exception as exc:
        raise support.CliError(f"invalid migration chain: {exc}") from exc
    try:
        cfg = config.resolve_config(authored, overlay)
    except ValueError as exc:
        raise support.CliError(f"init: {exc}") from exc

    for key in ("draft", "translated", "export", "covers", "templates"):
        paths[key].mkdir(parents=True, exist_ok=True)
    print("[init] created directories: draft translated export covers templates")

    if style_name is not None:
        (project_dir / "style.md").write_text(
            (style_body or "").rstrip("\n") + "\n", encoding="utf-8", newline="\n"
        )
        print(f"[init] style: {style_name} -> style.md")
        names = [name for name, _desc in styles_mod.list_styles(project_dir)]
        print(f"[init] available styles: {', '.join(names)} (or --style auto)")
    else:
        (project_dir / "style.md").unlink(missing_ok=True)

    config.save_config(project_dir, authored)
    print(f"[init] wrote {paths['config'].name}")

    if args.api_base:
        print(f"[init] providers: {args.api_base} (every job except characters, "
              "which follows glossary)")
    else:
        print("[init] providers: none authored - resolved through "
              "config.local.json")
    if overlay is not None:
        for path_key in config.inline_api_keys(overlay):
            print(f"[warn] {path_key} is an inline key - prefer api_key_env; "
                  "config.local.json is gitignored, so the overlay itself never "
                  "reaches this project's history")
        print(f"[init] [ok] config.local.json: {len(overlay)} key(s) resolve "
              "from the skill overlay (not copied into config.json)")

    novel_info: dict[str, Any] = {
        "title": args.title,
        "title_translated": None,
        "author": args.author,
        "source_url": args.source_url,
        "tags": [t.strip() for t in (args.tags or "").split(",") if t.strip()],
        "source_lang": args.source_lang,
        "target_lang": args.target_lang,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "cover": "covers/cover.jpg",
        "style": style_name if style_name is not None else "auto",
    }
    if args.background:
        novel_info["background"] = args.background
    paths["novel_info"].write_text(
        json.dumps(novel_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"[init] wrote {paths['novel_info'].name}")

    existing_state = (
        paths["glossary"].is_file()
        or paths["characters"].is_file()
        or paths["tn_history"].is_file()
        or paths["story_state"].exists()
    )
    if existing_state and not args.force:
        print(
            "[init] preserving existing glossary.json, characters.json,"
            " tn_history.json, and story_state.json (pass --force to reset)"
        )
    else:
        if existing_state:
            try:
                terms = glossary.load(project_dir).get("terms", [])
                note = f" ({len(terms)} term(s))" if isinstance(terms, list) else ""
            except (OSError, ValueError):
                note = ""
            print(
                f"[init] --force: resetting glossary.json{note}, characters.json,"
                " tn_history.json, and story_state.json"
            )
        glossary.save(project_dir, glossary.empty())
        characters.save(project_dir, characters.empty())
        paths["tn_history"].write_text("{}\n", encoding="utf-8", newline="\n")
        paths["story_state"].unlink(missing_ok=True)
        print(f"[init] initialized {paths['glossary'].name}, "
              f"{paths['characters'].name} and {paths['tn_history'].name}")

    shipped_templates = sorted(support.TEMPLATES_SRC_DIR.glob("*.md"))
    if not shipped_templates:
        raise support.CliError(f"no *.md templates found in {support.TEMPLATES_SRC_DIR}")
    print(f"[init] templates: {len(shipped_templates)} shipped template(s) "
          "resolve as the base layer - nothing is copied into templates/; "
          "drop a file there to override one")

    was_repo = vcs.is_repo(project_dir)
    for line in vcs.ensure_repo(project_dir):
        print(line)
    vcs.commit(project_dir, "init: reinitialize project" if was_repo else "init: scaffold project")

    repairs = project.repair_source_chapters(project_dir, chapters)
    _report_repairs(repairs)

    backfilled = project.backfill_frontmatter(chapters, args.title, args.author, args.source_url)
    if backfilled:
        print(f"[init] backfilled frontmatter on {backfilled} bare chapter(s)")

    manifest = project.sync_manifest(project_dir)
    print(f"[init] manifest: {len(manifest)} chapter(s)")
    status._report_ignored_chapters(project_dir)
    status._report_completeness(project_dir)

    total_added = 0
    total_skipped = 0
    catalogues_used = 0
    if support.CATALOGUES_DIR.is_dir():
        for cat_path in sorted(support.CATALOGUES_DIR.glob("*.json")):
            try:
                catalogue = glossary.load_catalogue(cat_path)
            except Exception as exc:
                print(f"[warn] catalogue {cat_path.name}: {exc}")
                continue
            if catalogue.get("language") != args.source_lang:
                continue
            added, skipped = glossary.seed(project_dir, catalogue, config.get_number(cfg, "seed_min_count"))
            total_added += added
            total_skipped += skipped
            catalogues_used += 1
            print(f"[init] {cat_path.name}: seeded {added} terms ({skipped} skipped as duplicates)")
    else:
        print(f"[warn] catalogues directory not found: {support.CATALOGUES_DIR}")
    print(
        f"[init] glossary seeded {total_added} terms from {catalogues_used} catalogue(s) "
        f"({total_skipped} skipped as duplicates)"
    )

    if args.style == "auto" and not args.skip_profile:
        try:
            prof = profile_mod.generate_profile(
                project_dir, cfg,
                int(cfg.get("style_sample_chapters",
                            config.DEFAULTS["style_sample_chapters"])),
                int(cfg.get("style_sample_chars",
                            config.DEFAULTS["style_sample_chars"])),
            )
            novel_info["style_profile"] = prof
            paths["novel_info"].write_text(
                json.dumps(novel_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
            )
            print(f"[init] style profile: {prof.get('style_summary', '')[:100]}")
        except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
            raise
        except Exception as exc:
            print(f"[warn] style profile generation failed: {exc}")

    try:
        cover_path = cover.ensure_cover(project_dir, novel_info, args.cover_url)
        print(f"[ok] cover ready: {cover_path}")
    except Exception as exc:
        print(f"[warn] cover setup failed: {exc}")

    vcs.commit(project_dir, "init: reseed after reinitialize" if was_repo else "init: backfill and seed")

    print("[ok] project initialized")
    print(f"     title:    {args.title}")
    print(f"     author:   {args.author}")
    print(f"     chapters: {len(manifest)} ({args.source_lang} -> {args.target_lang})")
    if novel_info.get("style") and novel_info["style"] != "auto":
        print(f"     style:    {novel_info['style']}")
    prof = novel_info.get("style_profile")
    if isinstance(prof, dict):
        print(f"     style:    auto profile ({str(prof.get('style_summary', ''))[:60]})")
    print("next step: translate --next N   (e.g. 'translate --next 3')")
    return 0


def cmd_sync(args: argparse.Namespace, project_dir: Path) -> int:
    """Re-scan source/ and rebuild the manifest after new chapters land.

    Also the ingestion pass: it repairs the source chapters that carry a
    site's heading or a duplicated opening (never a chapter that already
    has a translation - that one is reported), and it writes what the
    book is missing to logs/completeness.json.
    """
    paths = project.paths(project_dir)
    if not paths["manifest"].is_file():
        raise support.CliError(f"manifest not found in {project_dir} - run 'init' first")
    prev = support._load_manifest(project_dir)
    info = project.load_novel_info(project_dir)
    try:
        chapters = project.discover(project_dir)
        repairs = project.repair_source_chapters(project_dir, chapters)
        backfilled = project.backfill_frontmatter(
            chapters,
            str(info.get("title") or ""),
            str(info.get("author") or ""),
            str(info.get("source_url") or ""),
        )
        manifest = project.sync_manifest(project_dir)
    except ValueError as exc:
        raise support.CliError(f"cannot sync - {exc}") from exc
    if backfilled:
        print(f"[sync] backfilled frontmatter on {backfilled} chapter(s)")

    _report_repairs(repairs)
    status._report_completeness(project_dir)

    status._report_ignored_chapters(project_dir)

    prev_files = {e.get("file") for e in prev if e.get("file")}
    new_files = {e.get("file") for e in manifest if e.get("file")}
    added = sorted(new_files - prev_files)
    removed = sorted(prev_files - new_files)
    if added:
        print(f"[sync] added {len(added)} chapter(s): {', '.join(added)}")
    if removed:
        print(f"[sync] removed {len(removed)} chapter(s): {', '.join(removed)}")
    print(f"[ok] manifest: {len(manifest)} chapter(s)")
    vcs.commit(project_dir, "sync: rescan source")
    return 0


def _report_repairs(repairs: list[dict]) -> None:
    """What the ingestion pass changed, and what it left alone."""
    for record in repairs:
        for note in record["notes"]:
            if record["translated"]:
                print(f"[warn] {record['file']}: {note} - the chapter has a "
                      f"translation, so the source was left alone; re-translate "
                      f"it to pick the change up")
            else:
                print(f"[ok] {record['file']}: {note}")


def cmd_sync_config(args: argparse.Namespace, project_dir: Path) -> int:
    """Report what this project's config resolves to across its three layers.

    The overlay is no longer copied here: config.local.json is a layer that
    load_config composes at read time (code defaults <- config.local.json <-
    config.json), so this command writes nothing. Copying it would freeze a
    snapshot into config.json and a later edit to the overlay would silently
    lose to that stale project value -- the opposite of what the layer is for.
    What it prints instead is the resolution: the overlay's keys, and each
    provider job's endpoint and model as the three layers settle them.

    Exit 0 on success or no-op, 2 when the overlay is missing/unreadable/
    malformed, or when the layers do not resolve a usable config (a silent skip
    would point the next translate at a different model, which is worse than a
    loud failure)."""
    try:
        overlay = config.load_local_config(support.SKILL_ROOT)
    except ValueError as exc:
        raise support.CliError(f"cannot sync config: {exc}") from exc
    if overlay is None:
        path = config.local_config_path(support.SKILL_ROOT)
        print(f"[ok] no local config at {path} - nothing to sync")
        return 0
    if not (project_dir / "config.json").is_file():
        raise support.CliError(
            f"{project_dir / 'config.json'} not found - run 'init' first")

    for path_key in config.inline_api_keys(overlay):
        print(f"[warn] {path_key} is an inline key - prefer api_key_env; "
              "config.local.json is gitignored, so it never reaches this "
              "project's history")

    cfg = support._load_config(project_dir)
    keys = sorted(overlay)
    print(f"[ok] config.local.json: {len(keys)} key(s) resolve from the overlay "
          f"(config.json is not modified)")
    for key in keys:
        if key == "providers":
            continue
        print(f"[ok] {key} = {overlay[key]} (config.local.json)")
    for job in config.PROVIDER_JOBS:
        block = config.provider(cfg, job)
        print(f"[ok] {job:<10} {block.get('base_url') or '(none)'} "
              f"model={block.get('model') or '(unset)'}")
    print("[ok] layers: code defaults <- config.local.json <- config.json")
    return 0


def cmd_seed(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = support._load_config(project_dir)
    if args.min_count is not None:
        min_count = int(args.min_count)
    else:
        min_count = config.get_number(cfg, "seed_min_count")

    explicit = bool(args.catalogue)
    if explicit:
        cat_paths: list[Path] = []
        for raw in args.catalogue:
            path = Path(raw)
            if not path.is_file():
                raise support.CliError(f"catalogue not found: {path}")
            cat_paths.append(path)
    else:
        if not support.CATALOGUES_DIR.is_dir():
            raise support.CliError(f"catalogues directory not found: {support.CATALOGUES_DIR}")
        cat_paths = sorted(support.CATALOGUES_DIR.glob("*.json"))

    lang = cfg.get("source_lang")
    total_added = 0
    total_skipped = 0
    used = 0
    for cat_path in cat_paths:
        try:
            catalogue = glossary.load_catalogue(cat_path)
        except Exception as exc:
            if explicit:
                raise support.CliError(f"cannot load catalogue {cat_path}: {exc}") from exc
            print(f"[warn] catalogue {cat_path.name}: {exc}")
            continue
        if not explicit and catalogue.get("language") != lang:
            continue
        added, skipped = glossary.seed(project_dir, catalogue, min_count)
        total_added += added
        total_skipped += skipped
        used += 1
        print(f"[ok] {cat_path.name}: seeded {added} terms ({skipped} skipped as duplicates)")

    if used == 0:
        print(f"[warn] no catalogues matched (language={lang})")
        return 0
    print(f"[ok] seeded {total_added} terms ({total_skipped} skipped as duplicates) from {used} catalogue(s)")
    if total_added:
        vcs.commit(project_dir, f"seed: {total_added} glossary term(s)")
    return 0


def cmd_migrate(args: argparse.Namespace, project_dir: Path) -> int:
    """Upgrade a project to the current skill version by walking the
    per-version scripts in migrations/ (v001, v002, ...).

    The project's version comes from the RAW config.json "version" key --
    never from the load_config merge, which deep-merges DEFAULTS and so
    could not distinguish a stamped project from a defaulted one ("version"
    deliberately never enters config.DEFAULTS for exactly that reason).
    An already-current project still gets the interactive template
    maintenance pass (missing copies, differing prompts); the version
    stamp never moves. The pre-flight read tolerates a config that resolves
    no endpoint (_load_config_for_migrate): a migration makes no provider
    call, and refusing here would block the repair of the very state that
    leaves a project without one."""
    support._load_config_for_migrate(project_dir)
    if not support.TEMPLATES_SRC_DIR.is_dir():
        raise support.CliError(f"skill templates not found: {support.TEMPLATES_SRC_DIR}")

    confirm = support._confirm_template_refresh if sys.stdin.isatty() else None

    try:
        raw = json.loads((project_dir / "config.json").read_text(encoding="utf-8-sig"))
        src_version = int(raw.get("version", 0))
    except (OSError, TypeError, ValueError) as exc:
        raise support.CliError(
            f"cannot read version from {project_dir / 'config.json'}: {exc}"
        ) from exc

    try:
        steps = migrations.chain()
        cur = migrations.current_version()
    except Exception as exc:
        raise support.CliError(f"invalid migration chain: {exc}") from exc

    if src_version > cur:
        raise support.CliError(
            f"project config version {src_version} is newer than this skill's "
            f"chain ({cur}) - update the skill"
        )

    pending = [step for step in steps if step.VERSION > src_version]
    if not pending:
        print(f"[ok] project already at version {cur}")
        created = False
        if not args.dry_run and vcs.available() and not vcs.is_repo(project_dir):
            for line in vcs.ensure_repo(project_dir):
                print(line)
            created = True
        maintenance = migrations.common.sync_templates(
                project_dir, support.TEMPLATES_SRC_DIR, args.dry_run, args.force, confirm)
        for line in maintenance:
            print(("[dry-run] " + line) if args.dry_run else line)
        if not args.dry_run and (created or maintenance):
            vcs.commit(
                project_dir,
                "migrate: refresh templates" if maintenance
                else "migrate: backfill git repository",
            )
        return 0

    for step in pending:
        verb = "would apply" if args.dry_run else "applying"
        print(f"[migrate] {verb} v{step.VERSION:03d}: {step.DESCRIPTION}")
        for line in step.migrate(project_dir, support.TEMPLATES_SRC_DIR,
                                 args.dry_run, args.force, confirm):
            print(("[dry-run] " + line) if args.dry_run else line)
        if not args.dry_run:
            stamped = json.loads((project_dir / "config.json").read_text(encoding="utf-8-sig"))
            stamped["version"] = step.VERSION
            config.save_config(project_dir, stamped)
            vcs.commit(project_dir, f"migrate: v{step.VERSION:03d} {step.DESCRIPTION}")

    verb = "would migrate" if args.dry_run else "migrated"
    print(f"[ok] {verb} project: version {src_version} -> {pending[-1].VERSION}")
    print("next step: 'seed' for new catalogue terms; 'review glossary' to re-audit the glossary")
    return 0
