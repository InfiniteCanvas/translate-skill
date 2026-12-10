"""Style-voice commands: profile (regenerate the style profile) and styles
(list the style presets)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from lib import config, project, vcs
from lib.commands import support
from lib.llm import errors as llm_errors
from lib.story import profile as profile_mod, styles as styles_mod


def cmd_profile(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = support._load_config(project_dir)
    paths = project.paths(project_dir)
    novel_info = support._load_novel_info(project_dir)

    sample_chapters = (
        int(args.chapters) if args.chapters is not None
        else config.get_number(cfg, "style_sample_chapters")
    )
    sample_chars = (
        int(args.chars) if args.chars is not None
        else config.get_number(cfg, "style_sample_chars")
    )

    try:
        support._run_start(project_dir, cfg, None, "profile",
                   chapters=sample_chapters, chars=sample_chars)
        prof = profile_mod.generate_profile(project_dir, cfg, sample_chapters, sample_chars)
    except (llm_errors.LLMFatal, llm_errors.LLMExhausted):
        support._run_end(project_dir, "profile", "failed")
        raise
    except Exception as exc:
        support._fail(f"style profile generation failed: {type(exc).__name__}: {exc}")
        support._run_end(project_dir, "profile", "failed")
        return 1

    novel_info["style_profile"] = prof
    paths["novel_info"].write_text(
        json.dumps(novel_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print("[ok] style profile written to novel_info.json")
    vcs.commit(project_dir, "profile: regenerate style profile")
    if (project_dir / "style.md").is_file():
        print("[warn] style.md exists and takes precedence over the profile - delete it to activate the profile")
    print(f"style_summary: {prof.get('style_summary', '')}")
    support._run_end(project_dir, "profile", "completed")
    print(f"background: {prof.get('background', '')}")
    return 0


def cmd_styles(args: argparse.Namespace, project_dir: Path) -> int:
    rows = styles_mod.list_styles(project_dir)
    if not rows:
        print("(no style presets found)")
        return 0
    width = max(len(name) for name, _ in rows)
    for name, desc in rows:
        print(f"{name:<{width}}  {desc}")
    print("\nuse: init --style NAME   (or --style auto for a model-generated profile)")
    return 0
