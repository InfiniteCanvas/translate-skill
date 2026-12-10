"""EPUB build command (build-epub)."""

from __future__ import annotations

import argparse
from pathlib import Path

from lib.commands import support
from lib.ebook import epub


def cmd_build_epub(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = support._load_config(project_dir)
    novel_info = support._load_novel_info(project_dir)

    try:
        epub_path, ok, output = epub.build(project_dir, novel_info, cfg, bool(args.skip_check))
    except Exception as exc:
        support._fail(f"epub build failed: {type(exc).__name__}: {exc}")
        return 2

    print(f"[ok] epub: {epub_path}")
    if output and str(output).strip():
        print(str(output).rstrip())
    if ok is None:
        print("[warn] epubcheck skipped")
        return 0
    if ok:
        print("[ok] epubcheck passed")
        return 0
    support._fail("epubcheck failed")
    return 1
