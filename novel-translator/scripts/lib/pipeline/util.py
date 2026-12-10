"""Shared pipeline helpers: config-value coercion, non-negative count
validation, and chapter-spec parsing against the manifest.
"""

from __future__ import annotations

import re
from typing import Any

from lib import config
from lib.errors import PipelineError


_KEY_RE = re.compile(r"\{\{([^{}]+)\}\}")

_RANGE_RE = re.compile(r"^(\d+)\s*-\s*(\d+)$")



def _entry_number(entry: dict) -> int:
    return int(entry["number"])



def _entry_keys(entry: dict) -> set[str]:
    """Acceptable normalized name tokens for a manifest entry.

    CHAPTER_NNNN.md has no suffix any more, so there is nothing to strip here.
    The keys stay lowercase because _name_matches lowercases the spec first,
    which is what lets a user type "chapter_7" for CHAPTER_0007.md.
    _name_matches also tolerates a trailing ".xxx" on the SPEC side (a typed
    "CHAPTER_0007.zh.md" from the retired convention), which is a user-typing
    convenience and costs nothing -- but the manifest field it used to read
    from is gone."""
    file_l = str(entry.get("file", "")).strip().lower()
    core = file_l[:-3] if file_l.endswith(".md") else file_l
    num = _entry_number(entry)
    return {
        file_l,
        core,
        f"chapter_{num:04d}",
        f"chapter_{num}",
        str(num),
        f"{num:04d}",
    }



def _name_matches(item: str, entry: dict) -> bool:
    it = item.strip().lower().replace("\\", "/").split("/")[-1]
    it = re.sub(r"\.md$", "", it)
    it_nosuf = re.sub(r"\.[^.]+$", "", it)
    keys = _entry_keys(entry)
    return it in keys or it_nosuf in keys



def parse_range(spec: str, manifest: list[dict]) -> list[str]:
    """Resolve a spec ("1,3-5,CHAPTER_0007.md") to file names in manifest order.

    Items may be chapter numbers ("7"), inclusive ranges ("3-5"), or exact
    file names (an item like "CHAPTER_0007.zh.md" -- a retired source-naming
    convention -- still
    matches the manifest's "CHAPTER_0007.md"). Raises PipelineError when
    nothing matches an item.
    """
    if not manifest:
        raise PipelineError("manifest is empty - run 'init' first")
    entries = sorted(manifest, key=lambda e: int(e.get("order", 0)))
    picked: set[int] = set()
    unknown: list[str] = []

    for item in (part.strip() for part in spec.split(",")):
        if not item:
            continue
        m = _RANGE_RE.match(item)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo > hi:
                raise PipelineError(f"invalid chapter range '{item}': lower bound above upper bound")
            hits = {i for i, e in enumerate(entries) if lo <= _entry_number(e) <= hi}
        elif item.isdigit():
            n = int(item)
            hits = {i for i, e in enumerate(entries) if _entry_number(e) == n}
        else:
            hits = {i for i, e in enumerate(entries) if _name_matches(item, e)}
        if hits:
            picked.update(hits)
        else:
            unknown.append(item)

    if unknown:
        lo = min(_entry_number(e) for e in entries)
        hi = max(_entry_number(e) for e in entries)
        example = entries[0].get("file", "")
        raise PipelineError(
            f"no chapters match: {', '.join(unknown)} "
            f"(valid chapters: {lo}-{hi}, or file names like '{example}')"
        )
    return [entries[i]["file"] for i in sorted(picked)]



def _cfg_value(cfg: dict, key: str) -> Any:
    """Resolve key from cfg with the skill defaults as fallback (a missing
    key raises PipelineError) and require a number-compatible value: the
    numeric keys are int()/float()-coerced at the call sites, which would
    turn a JSON null or a free-text value into a bare TypeError, so those
    map to a clean PipelineError instead. Bool-only keys
    (glossary_auto_cleanup, tn_keep_low_confidence, auto_build_epub) read
    through here too -- including from tn_recheck -- so unlike
    config.get_number a bool passes."""
    if key in cfg:
        value: object = cfg[key]
    elif key in config.DEFAULTS:
        value = config.DEFAULTS[key]
    else:
        raise PipelineError(f"missing config key: {key}")
    if isinstance(value, bool):
        return value
    try:
        return config._as_number(key, value)
    except ValueError as exc:
        raise PipelineError(str(exc)) from exc



def _is_count(value: Any) -> bool:
    """Is `value` a non-negative int (a bool is not one)?"""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
