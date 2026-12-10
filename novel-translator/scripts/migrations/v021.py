"""v21: the character and voice sheet.

A new project-owned file (characters.json) and two new shipped prompts
(character_extract.md, consensus_characters.md), plus a new provider job
(`characters`) that inherits the glossary job's blocks when unauthored.

The file is the migration trigger in AGENTS.md: a project written before this
step has no characters.json, and the stage that reads it treats a missing file
as an empty sheet, so creating it here is what makes the sheet's presence
explicit rather than inferred. An existing file is NEVER touched -- it may hold
a human's edits, and this step has no opinion about them.

The config rewrite is the subtle half. `characters` joins PROVIDER_JOBS in this
same release, and seven earlier steps (v001-v004, v007, v008, v011) call
`common.materialize_config`, which folds the CURRENT normalized provider set
into config.json. A project walking the whole chain in one pass therefore
arrives here carrying a `providers.characters` block it never authored, equal to
the glossary block it was inherited from. v016 cannot remove it: that step
strips default-valued KEYS and the retired endpoint, but keeps the block, and a
normalized block carrying a real base_url and model is not default-valued. Left
in place it would freeze the job's models while `providers.glossary` moved on.

So this step DELETES the key when -- and only when -- its blocks are exactly
equal to the raw `providers.glossary` blocks (or `providers.translator` when
glossary is absent). Deletion, not a rewrite: only removing the key restores the
inheritance, and rewriting an already-equal block is a no-op that leaves the job
frozen. Both sides are normalized to block lists first, so the legacy bare-dict
shape compares correctly; block order matters, key order within a block does
not. A block that differs in any value was authored and is left alone.

The step reads only the project file (layers 0 and 2), never the machine
overlay (layer 1). When an overlay authors a characters block that DIFFERS
from glossary, deleting the project's mirror exposes that overlay value: the
job then resolves to the overlay's authored block -- the overlay chain working
as designed -- but the resolved model can change. The report therefore states
only the fact of the deletion, not where the job lands.

Consequence for the suite, stated because it is a deliberate invariant change:
after a full chain walk a migrated project no longer names EVERY provider job on
disk, because the one job that inherits another job is deliberately absent.
`tests/test_migrate.py` checks 1i, 1j2 and 9l exempt `characters` for that
reason.

The two new DEFAULTS keys and `max_character_updates` are deliberately NOT
materialized: they resolve through layer 0, and leaving them on disk at their
default value is what `tests/test_migrate.py` check 1f refuses.

Idempotent: the second run finds the file present and the key gone, writes
nothing, and reports only what it found.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from lib import characters, project

from . import common

VERSION = 21
DESCRIPTION = ("the character voice sheet: create characters.json, ship "
               "character_extract.md and consensus_characters.md, and drop an "
               "inherited providers.characters block so the job follows glossary")


def _blocks(value: object) -> list | None:
    """A job's blocks as a list, or None when absent/unsupported.

    Tolerates the legacy bare-dict shape, because this reads the RAW file.
    """
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list) and all(isinstance(b, dict) for b in value):
        return value
    return None


def _drop_inherited(project_dir: Path, dry_run: bool) -> list[str]:
    """Delete a providers.characters block that only mirrors its parent."""
    cfg_path = Path(project_dir) / "config.json"
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, dict):
        return []
    providers = raw.get("providers")
    if not isinstance(providers, dict) or "characters" not in providers:
        return []
    mine = _blocks(providers.get("characters"))
    if mine is None:
        return []
    parent = "glossary" if "glossary" in providers else "translator"
    theirs = _blocks(providers.get(parent))
    if theirs is None or mine != theirs:
        return []
    if not dry_run:
        del providers["characters"]
        project.atomic_write_text(
            cfg_path, json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
            newline="\n")
    return [f"[ok] config: dropped providers.characters - it equalled "
            f"providers.{parent}"]


def migrate(project_dir: Path, templates_src: Path,
            dry_run: bool = False, force: bool = False,
            confirm: Callable[[str], bool] | None = None) -> list[str]:
    project_dir = Path(project_dir)
    lines: list[str] = []
    if project.paths(project_dir)["characters"].is_file():
        lines.append("[ok] characters: characters.json already exists - "
                     "left untouched")
    else:
        if not dry_run:
            characters.save(project_dir, characters.empty())
        lines.append("[ok] characters: created characters.json (empty sheet)")
    lines += _drop_inherited(project_dir, dry_run)
    return lines + common.sync_templates(
        project_dir, templates_src, dry_run, force, confirm)
