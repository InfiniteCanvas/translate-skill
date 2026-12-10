"""Glossary upkeep commands: the glossary action dispatcher (replace, set,
merge, retire, search, count), expand and context, plus the shared cascade
drift-verify and confirmed-chapter flip helpers.

The cascade helpers (_flip_confirmed, _run_cascade_verify) are also called by
commands.verify and commands.review through this module object.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from lib import config, errors, project, replace, vcs
from lib.commands import maintenance, support
from lib.glossary import store as glossary, verify as verify_mod
from lib.llm import extract as llm_extract
from lib.logs import logger
from lib.pipeline import chat, growth, schemas, templates, util


def cmd_glossary(args: argparse.Namespace, project_dir: Path) -> int:
    """Dispatch on args.action: replace / set / merge / retire / search / count."""
    if args.action == "replace":
        return _cmd_glossary_replace(args, project_dir)
    if args.action == "set":
        return _cmd_glossary_set(args, project_dir)
    if args.action == "merge":
        return _cmd_glossary_merge(args, project_dir)
    if args.action == "retire":
        return _cmd_glossary_retire(args, project_dir)
    if args.action == "search":
        return _cmd_glossary_search(args, project_dir)
    if args.action == "count":
        return _cmd_glossary_count(args, project_dir)
    if args.action == "context":
        return cmd_glossary_context(args, project_dir)
    raise support.CliError(f"unknown glossary action: {args.action}")


def cmd_glossary_expand(args: argparse.Namespace, project_dir: Path) -> int:
    """Re-run GLOSSARY_EXPAND for already-translated chapters.

    The deliberate regeneration path for a stage whose in-pipeline failure is
    only a warning (`[warn] glossary expansion failed - continuing`): it reads
    the source + existing translation, proposes terms through the same helper
    the stage uses, and merges them into glossary.json. Translated text is
    never rewritten. Per-chapter failures are reported and counted; a provider
    outage (LLMExhausted) still aborts the whole command so it can resume.
    A PipelineError keeps whatever the call applied before the outage and
    re-raises; a resume re-proposes and merges idempotently.
    """
    cfg = support._load_config(project_dir)
    manifest = support._load_manifest(project_dir)
    support._probe_glossary(project_dir)
    files = util.parse_range(args.chapters, manifest)
    support._run_start(project_dir, cfg, manifest, "glossary expand",
               chapters=len(files))
    paths = project.paths(project_dir)
    template = templates._load_template(paths["templates"], "glossary_expand.md")
    merge_template = templates._load_template(paths["templates"], "glossary_merge.md")
    g = glossary.load(project_dir)
    applied: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    for file in files:
        entry = project.find_entry(manifest, file)
        if entry is None:
            print(f"[glossary] {file}: [warn] skipped - not in the manifest")
            skipped.append(file)
            continue
        if not (paths["source"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - source chapter missing")
            skipped.append(file)
            continue
        if not (paths["translated"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - not translated yet")
            skipped.append(file)
            continue
        tag = f"[CHAPTER_{int(entry.get('number', 0)):04d}]"
        try:
            ctx = growth.glossary_expand_context(project_dir, cfg, file, g)
            got, _skipped_terms = growth.expand_glossary_terms(
                project_dir, cfg, file, int(entry.get("order", 0)), tag, g,
                template, merge_template, ctx)
            glossary.save(project_dir, g)
        except errors.PipelineError:
            glossary.save(project_dir, g)
            support._run_end(project_dir, "glossary expand", "failed")
            raise
        except Exception as exc:
            print(f"[glossary] {file}: [warn] expansion failed: "
                  f"{type(exc).__name__}: {exc}")
            failed.append(file)
            continue
        print(f"[glossary] {file}: applied {len(got)} term(s)")
        applied.append(file)
    support._run_end(project_dir, "glossary expand", "completed",
             {"expanded": applied, "skipped": skipped, "failed": failed})
    print(f"[ok] glossary expand: {len(applied)} chapter(s) expanded, "
          f"{len(skipped)} skipped, {len(failed)} failed")
    if failed:
        support._fail("glossary expand: failed for " + ", ".join(failed))
        return 1
    if not applied:
        support._fail("glossary expand: no eligible translated chapters in range")
        return 1
    return 0


def cmd_glossary_context(args: argparse.Namespace, project_dir: Path) -> int:
    """Write a story context for the glossary terms that lack one.

    The terms pinned before the context field existed carry none, and the
    translator never sees one - the context is the sentence that tells a
    later chapter how this story uses a term, which is what stops it
    rendering that term a second way.

    This command walks the chapters, asks the model for a context for the
    terms that occur in them and still have none, and writes what it
    gets. It only ever ADDS a context: a term that already has one keeps
    it, and the term's pin, variants and alternative renderings are never
    touched.
    """
    cfg = support._load_config(project_dir)
    manifest = support._load_manifest(project_dir)
    paths = project.paths(project_dir)
    g = glossary.load(project_dir)
    pending = growth.pending_context_terms(g)
    if not pending:
        print("[ok] every glossary term already carries a context")
        return 0
    files = util.parse_range(args.chapters, manifest)
    if not files:
        raise support.CliError("no chapters in range")
    template = templates._load_template(paths["templates"], "glossary_context.md")
    support._run_start(project_dir, cfg, manifest, "glossary context",
               chapters=len(files))
    written = 0
    failed: list[str] = []
    for file in files:
        entry = project.find_entry(manifest, file)
        if entry is None:
            print(f"[glossary] {file}: [warn] skipped - not in the manifest")
            continue
        if not (paths["source"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - source chapter missing")
            continue
        if not (paths["translated"] / file).is_file():
            print(f"[glossary] {file}: [warn] skipped - not translated yet")
            continue
        still_pending = growth.pending_context_terms(g)
        if not still_pending:
            break
        tag = f"[CHAPTER_{int(entry.get('number', 0)):04d}]"
        try:
            ctx = growth.glossary_context_context(
                project_dir, cfg, file, g, still_pending)
            prompt = templates.fill(template, ctx, "glossary_context.md")
            resp = chat._chat(project_dir, cfg, "glossary", prompt,
                                  json_schema=schemas.CONTEXTS_SCHEMA,
                                  chapter=file)
            data = llm_extract.extract_json(resp)
            contexts = data.get("contexts") if isinstance(data, dict) else None
            if not isinstance(contexts, list):
                raise ValueError("contexts is not a list")
            applied, _skipped = growth.apply_contexts(g, contexts)
            glossary.save(project_dir, g)
        except errors.PipelineError:
            glossary.save(project_dir, g)
            support._run_end(project_dir, "glossary context", "failed")
            raise
        except Exception as exc:
            print(f"[glossary] {file}: [warn] context failed: "
                  f"{type(exc).__name__}: {exc}")
            failed.append(file)
            continue
        written += applied
        print(f"{tag} [ok] wrote {applied} context(s)")
    left = growth.pending_context_terms(g)
    support._run_end(project_dir, "glossary context", "completed",
             {"written": written, "failed": failed})
    print(f"[ok] glossary context: wrote {written} context(s); "
          f"{len(left)} term(s) still carry none")
    if failed:
        support._fail("glossary context: failed for " + ", ".join(failed))
        return 1
    return 0


def _flip_confirmed(project_dir: Path, manifest: list[dict],
                    confirmed: list[str]) -> None:
    """Mark every confirmed chapter needs-review in the manifest, in memory.

    The one write a verify result performs on project state, shared by the
    `verify` command and the cascade check so the two can never disagree about
    which chapters a confirmation re-translates. A chapter the manifest does
    not list cannot be flipped and is reported rather than invented.

    The manifest is saved by the caller, and only when `confirmed` is
    non-empty: a scan that confirmed nothing must not rewrite the file.
    """
    known = {entry.get("file") for entry in manifest}
    for chapter in confirmed:
        if chapter not in known:
            print(f"[warn] verify: {chapter} is not in the manifest - "
                  "confirmed, but its status cannot be flipped")
            continue
        project.set_status(manifest, chapter, "needs-review")


def _chapters_with_term(project_dir: Path, terms: list[str]) -> set[str]:
    """The chapters whose SOURCE contains any of the given glossary terms.

    This is the cascade check's scope, and it is the same question stage 1
    asks -- matched with glossary.count_in_text, the deterministic counter the
    balance advisory and the `glossary count` command already use -- rather
    than a second notion of "contains" that could disagree with it.

    Source-side, not translation-side: verify's stage 1 matches a chapter's
    SOURCE against the glossary and then asks how the translation rendered the
    matched terms, so a chapter the edited term never appears in is one verify
    would scan and find nothing about. An edited term that occurs nowhere
    yields an empty set, and the caller skips the scan entirely rather than
    paying for a whole-book pass that has no subject."""
    needles = [t for t in terms if t]
    if not needles:
        return set()
    entry = {"source": needles[0], "variants": needles[1:]}
    hits: set[str] = set()
    for chapter in project.discover(project_dir):
        try:
            _frontmatter, body = project.read_chapter(chapter.path)
        except (OSError, ValueError):
            continue
        if glossary.count_in_text(entry, body):
            hits.add(chapter.file)
    return hits


def _run_cascade_verify(args: argparse.Namespace, project_dir: Path,
                        cfg: dict, terms: list[str], origin: str) -> int:
    """Run the scoped drift scan after a glossary change; return an exit code.

    A confirmation here means exactly what it means to the `verify` command,
    and the chapter is treated the same way: it is flipped to `needs-review`
    through the shared _flip_confirmed, behind the same "only when something
    was confirmed" guard on the manifest save. An edit that drifts is drift the
    manual command would have found anyway, and a chapter left `translated`
    hides a finding whose only remedy is re-translating it.

    Two artifacts it deliberately does not write. It writes no
    `logs/verify.jsonl`, because verify_project() never writes it -- the JSONL
    is cmd_verify's, a whole-book result set of one line per chapter examined,
    and a scoped cascade has no path to it. And it writes no `glossary.json`,
    because that file feeds the translator's pinned-terms list: a confirmed
    entry is reported as a contamination record for a human to act on.

    Its findings are logged as the `verify_cascade` trace event, the separate
    artifact this check has always reported to.

    0 unless --strict turned a confirmation into a failure, so the default is
    advisory: an existing automation call that edits the glossary keeps exiting
    0 even when the scan finds drift, because --strict governs the exit code
    and nothing else. Flipping a chapter is not an exit-code decision.
    --no-verify opts out of the scan and the flip together.

    No chapters containing the term means no subject for the scan: the edited
    term reaches no translated chapter, so there is nothing it could have
    contaminated and no call is made."""
    if getattr(args, "no_verify", False):
        return 0
    affected = _chapters_with_term(project_dir, terms)
    if not affected:
        print(f"[verify] cascade check after {origin}: "
              f"{', '.join(repr(t) for t in terms)} occurs in no chapter - "
              f"nothing to re-check")
        return 0
    result = verify_mod.verify_project(project_dir, cfg, chapters=affected)
    confirmed = result["confirmed_chapters"]
    print(f"[verify] cascade check after {origin}: {len(affected)} chapter(s) "
          f"carry the edited term, {result['flagged']} flagged by the "
          f"deterministic stage, {result['confirmed']} term/chapter "
          f"finding(s) confirmed across {result['calls']} call(s)")
    live = glossary.load(project_dir)
    for term in terms:
        if term and glossary.find(live, term) is None:
            print(f"[verify] {term!r} is no longer a pinned glossary term, so "
                  f"the deterministic stage has nothing to match it against; "
                  f"those chapters were re-checked against the glossary as it "
                  f"now stands")
    if confirmed:
        manifest = support._load_manifest(project_dir)
        _flip_confirmed(project_dir, manifest, confirmed)
        project.save_manifest(project_dir, manifest)
    for chapter in confirmed:
        print(f"[warn] verify: {chapter} -> needs-review: forcing "
              f"the edited rendering mistranslates this chapter")
    for term in result["contaminated_terms"]:
        print(f"[warn] verify: glossary contamination: {term['source']!r} "
              f"pinned as {term['pinned']!r} mistranslates in "
              f"{', '.join(term['chapters'])} - the entry itself is wrong, so "
              f"the next chapter translated against it repeats this")
    for error in result["errors"]:
        print(f"[warn] verify: {error}")
    logger.log_event(project_dir, {
        "event": "verify_cascade",
        "origin": origin,
        "terms": terms,
        "chapters": sorted(affected),
        "examined": result["examined"],
        "flagged": result["flagged"],
        "confirmed": result["confirmed"],
        "calls": result["calls"],
        "confirmed_chapters": confirmed,
        "errors": result["errors"],
    })
    if confirmed and getattr(args, "strict", False):
        support._fail(f"{origin}: {len(confirmed)} chapter(s) confirmed glossary drift "
              f"from this change (--strict)")
        return 1
    return 0


def _cmd_glossary_replace(args: argparse.Namespace, project_dir: Path) -> int:
    """Behaviorally identical to the pre-step-1 `glossary replace`; --no-build
    only short-circuits the post-success auto epub build."""
    support._probe_glossary(project_dir)
    cfg = support._load_config_lenient(project_dir)
    prefix = "[dry-run] " if args.dry_run else ""
    try:
        result = replace.glossary_replace(
            project_dir, args.source, args.translation,
            dry_run=args.dry_run, keep_alt=bool(args.keep_alt),
        )
    except replace.ReplaceError as exc:
        raise support.CliError(str(exc)) from exc
    gz = result["glossary"]
    if gz["noop"]:
        print(f"[glossary] noop: '{gz['source']}' already translates as '{gz['new']}'")
        return 0
    if args.keep_alt:
        alt_note = " (alt_translations kept)"
    elif gz["pruned_alt"]:
        alt_note = f" (pruned alt: {', '.join(gz['pruned_alt'])})"
    else:
        alt_note = ""
    print(f"{prefix}[glossary] '{gz['source']}' translation: "
          f"'{gz['old']}' -> '{gz['new']}'{alt_note}")
    maintenance._print_replacement(result["chapters"], args.dry_run, gz["old"])
    if not args.dry_run:
        vcs.commit(project_dir, f"glossary replace: '{gz['source']}' -> '{gz['new']}'")
        if not args.no_build:
            support._maybe_autobuild(
                project_dir, cfg, "glossary replace", result["chapters"]["changed"] > 0
            )
        return _run_cascade_verify(
            args, project_dir, cfg or config.DEFAULTS, [gz["source"]],
            "glossary replace")
    return 0


def _cmd_glossary_set(args: argparse.Namespace, project_dir: Path) -> int:
    """Atomic multi-field metadata edit on a single entry; idempotent and
    metadata-only (never rewrites chapters -- use `glossary replace` for that).
    A no-op diff exits 0 without saving."""
    support._probe_glossary(project_dir)
    g = glossary.load(project_dir)
    entry = glossary.find(g, args.source)
    if entry is None:
        raise support.CliError(f"no glossary entry for '{args.source}'")
    if not any([
        args.translation is not None,
        args.definition is not None,
        args.context is not None,
        args.category is not None,
        args.add_variant,
        args.remove_variant,
        args.alt_translations is not None,
        args.add_alt,
        args.remove_alt,
    ]):
        raise support.CliError(
            "glossary set requires at least one of "
            "--translation/--definition/--context/--category/--add-variant/"
            "--remove-variant/--alt-translations/--add-alt/--remove-alt"
        )
    try:
        new_entry, changes = glossary.set_fields(
            entry,
            translation=args.translation,
            definition=args.definition,
            context=args.context,
            category=args.category,
            add_variant=args.add_variant,
            remove_variant=args.remove_variant,
            alt_translations=args.alt_translations,
            add_alt=args.add_alt,
            remove_alt=args.remove_alt,
        )
    except ValueError as exc:
        raise support.CliError(str(exc)) from exc
    if not changes:
        print(f"[glossary] noop: set '{args.source}': already up-to-date")
        return 0
    entry.update(new_entry)
    glossary.save(project_dir, g)
    for field, old_v, new_v in changes:
        print(f"[glossary] set '{args.source}': {field} "
              f"{old_v!r} -> {new_v!r}")
    if entry.get("category") == "unit":
        warn = glossary.unit_translation_warning(args.source, entry.get("translation"))
        if warn is not None:
            print(f"[warn] {warn}")
    vcs.commit(project_dir, f"glossary set: {args.source}")
    return _run_cascade_verify(
        args, project_dir, support._load_config_lenient(project_dir) or config.DEFAULTS,
        [str(entry.get("source") or args.source)], "glossary set")


def _cmd_glossary_merge(args: argparse.Namespace, project_dir: Path) -> int:
    """Fold --remove into --keep (variants/alts/definition unioned); append
    --remove to top-level 'retired'. Already-retired --remove is a friendly
    no-op exit 0; --keep == --remove is a usage error."""
    if args.keep == args.remove:
        raise support.CliError(
            f"--keep and --remove must be distinct ('{args.keep}')"
        )
    support._probe_glossary(project_dir)
    g = glossary.load(project_dir)
    if args.remove in glossary.retired_sources(g):
        print(f"[glossary] noop: merge: '{args.remove}' already retired")
        return 0
    try:
        kept, removed_key, variants_added, alt_added, def_filled = (
            glossary.merge_entries(g, args.keep, args.remove, remove_literal=args.remove)
        )
    except ValueError as exc:
        raise support.CliError(str(exc)) from exc
    glossary.save(project_dir, g)
    extras = []
    extras.append(f"variants +{variants_added}")
    extras.append(f"alt +{alt_added}")
    if def_filled:
        extras.append("definition filled")
    print(f"[glossary] merged '{removed_key}' into '{kept.get('source')}' "
          f"({', '.join(extras)})")
    vcs.commit(project_dir, f"glossary merge: '{removed_key}' into '{kept.get('source')}'")
    return _run_cascade_verify(
        args, project_dir, support._load_config_lenient(project_dir) or config.DEFAULTS,
        [str(kept.get("source") or args.keep), str(removed_key or args.remove)],
        "glossary merge")


def _cmd_glossary_retire(args: argparse.Namespace, project_dir: Path) -> int:
    """Single-source retire. Distinguishes 'already retired' (no-op exit 0)
    from 'no matching entry' (exit 2) -- glossary.retire() collapses both."""
    support._probe_glossary(project_dir)
    g = glossary.load(project_dir)
    if args.source in glossary.retired_sources(g):
        print(f"[glossary] noop: already retired: {args.source}")
        return 0
    removed = glossary.retire(project_dir, [args.source], source_literal=args.source)
    if not removed:
        raise support.CliError(f"no glossary entry for '{args.source}'")
    print(f"[glossary] retired: {args.source}")
    vcs.commit(project_dir, f"glossary retire: {args.source}")
    return _run_cascade_verify(
        args, project_dir, support._load_config_lenient(project_dir) or config.DEFAULTS,
        [str(removed[0] if removed else args.source)], "glossary retire")


def _cmd_glossary_search(args: argparse.Namespace, project_dir: Path) -> int:
    """Read-only lookup: case-insensitive substring plus fuzzy Levenshtein
    (<= --max-distance, default: config fuzzy_max_distance) across
    source/variants/translation/alt_translations. Exit 0 with matches, 1 with
    none (grep convention)."""
    cfg = support._load_config_lenient(project_dir)
    if args.max_distance is not None:
        max_distance = int(args.max_distance)
    elif cfg is None or "fuzzy_max_distance" not in cfg:
        max_distance = int(config.DEFAULTS["fuzzy_max_distance"])
    else:
        max_distance = int(config.get_number(cfg, "fuzzy_max_distance"))
    if max_distance < 0:
        raise support.CliError("--max-distance must be >= 0")
    term = args.term.strip()
    if not term:
        raise support.CliError("search term must be non-empty")
    support._probe_glossary(project_dir)
    g = glossary.load(project_dir)
    result = glossary.search(g, term, max_distance=max_distance)
    matches = result["matches"]
    retired = result["retired"]

    if not matches:
        for src, distance in retired:
            note = f" (distance {distance})" if distance > 0 else ""
            print(f"[glossary] retired match: '{src}'{note}")
        print(f"[glossary] no matches for '{term}'")
        return 1

    n = len(matches)
    note = f" (fuzzy distance <= {max_distance})" if max_distance > 0 else ""
    print(f"[glossary] {n} match{'es' if n != 1 else ''} for '{term}'{note}")
    for match in matches:
        entry = match["entry"]
        source = entry.get("source") or ""
        translation = entry.get("translation") or ""
        category = entry.get("category") or "other"
        bits = []
        for kind, text, distance in match["hits"]:
            label = kind if kind in ("source", "translation") else f"{kind} '{text}'"
            bits.append(
                f"= {label}" if distance == 0 else f"~ {label} (distance {distance})"
            )
        print(f"  {source} -> {translation} [{category}]  {'; '.join(bits)}")
    for src, distance in retired:
        note = f" (distance {distance})" if distance > 0 else ""
        print(f"[glossary] retired match: '{src}'{note}")
    return 0


def _cmd_glossary_count(args: argparse.Namespace, project_dir: Path) -> int:
    """Read-only significance check: count TERM (+ --variants) occurrences
    across the source chapters and judge the total against the significance
    threshold (default: config min_term_occurrences). Exit 0 at or above the
    threshold, 1 below it."""
    cfg = support._load_config_lenient(project_dir)
    if args.min is not None:
        threshold = int(args.min)
    elif cfg is None or "min_term_occurrences" not in cfg:
        threshold = int(config.DEFAULTS["min_term_occurrences"])
    else:
        threshold = int(config.get_number(cfg, "min_term_occurrences"))
    if threshold < 0:
        raise support.CliError("--min must be >= 0")
    term = args.term.strip()
    if not term:
        raise support.CliError("glossary count: TERM must be non-empty")
    variants = [v.strip() for v in (args.variants or "").split(",") if v.strip()]

    discovered = project.discover(project_dir)
    chapters = None
    if args.chapters:
        entries = [{"file": c.file, "number": c.number}
                   for c in discovered]
        picked = set(util.parse_range(args.chapters, entries))
        chapters = [c for c in discovered if c.file in picked]
    scanned = len(chapters or discovered)

    try:
        total, hits = glossary.count_term_in_chapters(
            project_dir, term, variants, chapters=chapters
        )
    except ValueError as exc:
        raise support.CliError(f"cannot count - {exc}") from exc
    note = f" (+{len(variants)} variant(s))" if variants else ""
    print(f"[glossary] count '{term}'{note} across {scanned} chapter(s)")
    for file, count in hits:
        print(f"[glossary] {file}: {count}")
    print(f"[glossary] total: {total} occurrence(s) in {len(hits)}/{scanned} chapter(s)")
    if total >= threshold:
        print(f"[ok] '{term}' meets the significance threshold (min {threshold})")
        return 0
    print(f"[warn] '{term}' is below the significance threshold: {total} < {threshold}")
    return 1
