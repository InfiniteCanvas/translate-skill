"""Maintenance commands: ping (provider reachability) and util replace, plus
the shared replace-report printer and ping probe helpers."""

from __future__ import annotations

import argparse
from pathlib import Path

from lib import config, replace, vcs
from lib.commands import support
from lib.llm import core as llm_core, probe as llm_probe


def cmd_ping(args: argparse.Namespace, project_dir: Path) -> int:
    cfg = support._load_config(project_dir)
    failed = False
    probed: set[tuple] = set()
    for job in config.PROVIDER_JOBS:
        blocks = config.provider_list(cfg, job)
        multi = len(blocks) > 1
        seen: dict[str, int] = {}
        for i, pcfg in enumerate(blocks):
            probed.add(_ping_key(pcfg))
            label = f"{job}[{i}]" if multi else f"{job:<10}"
            ok, model = _ping_one(label, pcfg)
            if not ok:
                failed = True
                continue
            if multi and model in seen:
                print(f"[warn] {job}[{i}]: same model as {job}[{seen[model]}] "
                      f"({model}) - candidates will be near-identical")
            else:
                seen.setdefault(model, i)
    for job in config.PROVIDER_JOBS:
        if job == "consensus" or len(config.provider_list(cfg, job)) < 2:
            continue
        cblock = config.consensus_provider(cfg, job)
        key = _ping_key(cblock)
        if key in probed:
            continue
        probed.add(key)
        ok, _model = _ping_one(f"consensus({job})", cblock)
        if not ok:
            failed = True
    if failed:
        support._fail("ping: one or more providers unreachable")
        return 2
    print("[ok] all providers reachable")
    return 0


def _ping_err(exc: Exception) -> str:
    """Compact per-job error line for ping output."""
    return f"{type(exc).__name__}: {str(exc)[:120]}"


def _ping_key(block: dict) -> tuple:
    """Identity of a provider block for ping's already-probed set: two blocks
    agreeing on all four fields are the same endpoint, model and credential,
    so probing the second would prove nothing the first did not."""
    return (str(block.get("base_url", "")), str(block.get("model") or ""),
            str(block.get("api_key_env") or ""), str(block.get("api_key") or ""))


def _ping_one(label: str, pcfg: dict) -> tuple[bool, str | None]:
    """Probe one block and print its line. Returns (ok, resolved model).

    Shared by the per-job loop and the per-job-arbitrator pass so both report
    identically and -- more importantly -- fail identically, onto the same
    exit-2 path. A hosted provider may not serve /models (or auth-gate it); a
    minimal chat completion still proves routing + auth work.
    """
    base_url = str(pcfg.get("base_url", ""))
    try:
        resolved = llm_probe.resolve_model(
            base_url, headers=llm_core.auth_headers(pcfg),
            protocol=pcfg.get("protocol", "openai"))
        extra = f" (config model: {pcfg['model']})" if pcfg.get("model") else ""
        print(f"[ok] {label} {base_url} -> {resolved}{extra}")
        return True, str(pcfg["model"]) if pcfg.get("model") else resolved
    except Exception as exc:
        if not pcfg.get("model"):
            print(f"[FAIL] {label} {base_url} -> {_ping_err(exc)}")
            return False, None
        try:
            llm_probe.probe(pcfg)
            print(
                f"[ok] {label} {base_url} -> {pcfg['model']} "
                f"(chat ok; /models failed: {_ping_err(exc)})"
            )
            return True, str(pcfg["model"])
        except Exception as exc2:
            print(
                f"[FAIL] {label} {base_url} -> "
                f"/models: {_ping_err(exc)}; chat: {_ping_err(exc2)}"
            )
            return False, None


def cmd_util(args: argparse.Namespace, project_dir: Path) -> int:
    if args.action != "replace":
        raise support.CliError(f"unknown util action: {args.action}")
    source = args.source.strip()
    target = args.target.strip()
    if not source or not target:
        raise support.CliError("--source and --target must be non-empty")
    manifest = support._load_manifest(project_dir)
    cfg = support._load_config_lenient(project_dir)
    prefix = "[dry-run] " if args.dry_run else ""
    print(f"{prefix}[util] replace '{source}' -> '{target}'")
    try:
        result = replace.replace_chapters(
            project_dir, manifest, source, target, dry_run=args.dry_run
        )
    except replace.ReplaceError as exc:
        raise support.CliError(str(exc)) from exc
    _print_replacement(result, args.dry_run, source)
    if not args.dry_run:
        vcs.commit(project_dir, f"util replace: '{source}' -> '{target}'")
        support._maybe_autobuild(project_dir, cfg, "util replace", result["changed"] > 0)
    return 0


def _print_replacement(result: dict, dry_run: bool, old: str) -> None:
    """Shared console report for util/glossary replace chapter rewrites."""
    prefix = "[dry-run] " if dry_run else ""
    for file, count in result["per_chapter"]:
        print(f"{prefix}[replace] {file}: {count} occurrence(s)")
    for file in result["missing"]:
        print(f"[warn] translated/{file} listed as translated but missing")
    for file in result.get("unpairable", []):
        print(f"[warn] {file}: source and translation have different line "
              f"counts - the paragraphs cannot be paired, so nothing was "
              f"rewritten in it")
    if result["occurrences"] == 0:
        print(f"{prefix}[warn] no occurrences of '{old}' found "
              f"({result['scanned']} chapter(s) scanned)")
    else:
        print(f"{prefix}[ok] replaced {result['occurrences']} occurrence(s) in "
              f"{result['changed']} chapter(s) ({result['scanned']} scanned)")
    paragraphs = result.get("paragraphs")
    if paragraphs:
        print(f"{prefix}[ok] {paragraphs} paragraph(s) rewritten")
