"""Contextual character and voice sheet: storage, matching, rendering, merging.

Character file (characters.json) layout:

    {"version": 1, "characters": [entry, ...]}

Entry schema:

    source                str    canonical source-language name (unique key)
    aliases               [str]  source-script nicknames and titles, matched
                                 alongside source
    name                  str    canonical English name
    pronouns              str    "he/him" | "she/her" | "they/them" | "unknown"
    voice                 str    speech register cue, <= 160 characters
    address_forms         {str: str}  target source name -> how this character
                                 addresses them
    first_seen_chapter    str    chapter filename, set once
    last_updated_chapter  str    chapter filename, stamped only on a change

The sheet is advisory context, never a gate. references/file-formats.md
§ characters.json carries the storage, read, merge, precedence and rendering
contracts and the reasoning behind them; this docstring states only the API.

read() returns (sheet, reason) and prints nothing, so the caller owns the
console line and its chapter tag. save_diff() likewise returns reason lines.
"""

import copy
import json
from pathlib import Path

from lib import project
from lib.glossary import store

VOICE_MAX = 160
DEFAULT_MAX_UPDATES = 15
_GUIDANCE = ("These entries record what earlier chapters established; use them "
             "as evidence for pronoun and register consistency.")


def empty() -> dict:
    """A fresh, empty character sheet."""
    return {"version": 1, "characters": []}


def _text(value: object) -> str:
    """A stripped string, or "" for anything that is not a non-blank string."""
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _oneline(value: object) -> str:
    """A stored value collapsed to one line for prompt rendering.

    Model-authored text would otherwise reach the prompt verbatim, and one
    stored newline could forge a second block header or a fake bullet.
    """
    return " ".join(_text(value).split())


def _key(entry: dict) -> str:
    """The entry's trimmed source: the merge and lookup key.

    The stored source field is never rewritten, so a hand-written padded entry
    still matches chapter text and still merges with its canonical proposal
    without forking a second entry, and the disk-wins comparison stays a
    verbatim comparison against the snapshot.
    """
    return str(entry.get("source", "")).strip()


def _entries(data: dict) -> list[dict]:
    """The sheet's well-formed entries: dicts with a non-blank string source."""
    if not isinstance(data, dict):
        return []
    characters = data.get("characters")
    if not isinstance(characters, list):
        return []
    return [e for e in characters if isinstance(e, dict) and _text(e.get("source"))]


def _first_index(entries: list) -> dict[str, int]:
    """Trimmed source -> the index of its FIRST well-formed occurrence.

    First-wins everywhere, matching read()'s dedupe: a last-wins index would
    compare the snapshot's first copy against a different disk copy and report
    a manual edit that never happened.
    """
    index: dict[str, int] = {}
    for i, entry in enumerate(entries):
        if isinstance(entry, dict) and _text(entry.get("source")):
            index.setdefault(_key(entry), i)
    return index


def _aliases(entry: dict) -> list[str]:
    """The entry's non-blank trimmed aliases, or [] when the field is not a list.

    Iterating a string would turn a malformed aliases field into
    single-character matchables that match everywhere in the chapter.
    """
    values = entry.get("aliases")
    return [a.strip() for a in values if _text(a)] if isinstance(values, list) else []


def _recency(entry: dict) -> int:
    """The chapter number in last_updated_chapter, or 0 when it names none."""
    match = project.CHAPTER_RE.match(str(entry.get("last_updated_chapter") or ""))
    return int(match.group(1)) if match else 0


def read(project_dir: Path) -> tuple[dict, str | None]:
    """(sheet, reason) for characters.json; prints NOTHING.

    A missing file gives (empty(), None). An unreadable or wrong-shaped file
    gives (empty(), reason). A readable file keeps its well-formed entries and
    every other top-level key, and returns a reason counting malformed and
    duplicate entries, which stay on disk. A kept entry is a VERBATIM copy of
    the disk entry: nothing is coerced. An EMPTY sheet with a reason means no
    model call should be spent; a non-empty one is usable.
    """
    path = project.paths(project_dir)["characters"]
    if not path.is_file():
        return empty(), None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return empty(), f"characters.json unreadable ({exc})"
    if not isinstance(raw, dict) or not isinstance(raw.get("characters"), list):
        return empty(), "characters.json must hold an object with a characters array"
    kept: list[dict] = []
    seen: set[str] = set()
    dropped = dupes = 0
    for entry in raw["characters"]:
        if not (isinstance(entry, dict) and _text(entry.get("source"))):
            dropped += 1
            continue
        key = _key(entry)
        if key in seen:
            dupes += 1
            continue
        seen.add(key)
        kept.append(entry)
    data = dict(raw)
    data["characters"] = kept
    data.setdefault("version", 1)
    problems = []
    if dropped:
        problems.append(f"ignored {dropped} malformed entry/entries")
    if dupes:
        problems.append(f"ignored {dupes} duplicate source(s)")
    if problems:
        return data, ("characters.json: " + "; ".join(problems)
                      + " (left untouched on disk)")
    return data, None


def save(project_dir: Path, data: dict) -> None:
    """Write characters.json as UTF-8 JSON (ensure_ascii=False, indent 2)."""
    project.atomic_write_text(
        project.paths(project_dir)["characters"],
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", newline="\n",
    )


def snapshot(data: dict) -> dict[str, dict]:
    """Deep copies of the sheet's entries keyed by trimmed source, taken BEFORE
    a stage merges into them, so a later in-memory change cannot move the
    baseline with it."""
    snapshot: dict[str, dict] = {}
    for entry in _entries(data):
        snapshot.setdefault(_key(entry), copy.deepcopy(entry))
    return snapshot


def contextual(data: dict, body: str, cap: int) -> list[tuple[dict, int]]:
    """[(entry, count)] for characters appearing in body, ranked by count desc,
    then last_updated_chapter recency desc, then source asc, capped.

    Matching is store.contextual's cross-entry longest-first alternation over
    an adapted view carrying the FULL entry dicts. The delegation is UNCAPPED:
    store.contextual sorts (-count, source) and truncates at its own cap,
    which would discard the recency tie-break before this ranking saw it.
    """
    entries = _entries(data)
    if not entries or not isinstance(body, str):
        return []
    try:
        limit = int(cap)
    except (TypeError, ValueError):
        return []
    if limit <= 0:
        return []
    view = {"terms": [dict(e, source=_key(e), variants=_aliases(e)) for e in entries]}
    pairs = store.contextual(view, body, len(view["terms"]))
    ranked = sorted(pairs, key=lambda p: (-p[1], -_recency(p[0]), _key(p[0])))
    return ranked[:limit]


def _character_line(entry: dict) -> str:
    """One rendered sheet line, every value collapsed to a single line."""
    source = _oneline(entry.get("source"))
    name = _oneline(entry.get("name")) or source
    inner = " / ".join([source] + [_oneline(a) for a in _aliases(entry)])
    pronouns = _oneline(entry.get("pronouns"))
    if pronouns.lower() == "unknown":
        pronouns = ""
    if pronouns:
        inner = f"{inner}, {pronouns}"
    line = f"- {name} ({inner})"
    voice = _oneline(entry.get("voice"))
    if voice:
        line += f": {voice}"
    forms = entry.get("address_forms")
    if isinstance(forms, dict):
        parts = [f"{_oneline(t)} -> {_oneline(f)}" for t, f in forms.items()
                 if _text(t) and _text(f)]
        if parts:
            line += " Address: " + "; ".join(parts)
    return line


def render_section(matched: list[tuple[dict, int]]) -> str:
    """The [Character Voices] block, or "" when nothing matched.

    The closing guidance line is prompt-agnostic: the block reaches TRANSLATE,
    FAITH and PATCH, whose numbered task lists differ, so it names no task
    number and no verdict rule.
    """
    if not matched:
        return ""
    lines = ["[Character Voices]"]
    lines.extend(_character_line(entry) for entry, _count in matched)
    lines.append(_GUIDANCE)
    return "\n".join(lines)


def render_known(matched: list[tuple[dict, int]]) -> str:
    """The matched entries as a JSON array for the extraction prompt, or "".

    The same SET the injected block carries, in a larger rendering: JSON field
    names and quoting make it roughly 1.4x the compact block. json.dumps escapes
    newlines and quotes, so this payload cannot break the prompt's structure.
    """
    if not matched:
        return ""
    rows = []
    for entry, _count in matched:
        forms = entry.get("address_forms")
        rows.append({
            "source": entry.get("source"),
            "aliases": _aliases(entry),
            "name": _text(entry.get("name")),
            "pronouns": _text(entry.get("pronouns")),
            "voice": _text(entry.get("voice")),
            "address_forms": forms if isinstance(forms, dict) else {},
        })
    return json.dumps(rows, ensure_ascii=False)


def _pinned_name(g: dict | None, source: str) -> str:
    """The glossary translation for an EXACT source match, else "".

    store.find also matches variants, and a variant match means this
    character's source is an alias of some other term -- that term's
    translation is not this character's name, so it must not pin.
    """
    for term in (g or {}).get("terms", []):
        if isinstance(term, dict) and _text(term.get("source")) == source:
            return _text(term.get("translation"))
    return ""


def _blank_entry(source: str, chapter_name: str) -> dict:
    """The canonical shape for a character the sheet has not seen before."""
    return {"source": source, "aliases": [], "name": "", "pronouns": "unknown",
            "voice": "", "address_forms": {}, "first_seen_chapter": chapter_name}


def _malformed_field(row: dict) -> str:
    """The first malformed optional field's description, or "" when all fit."""
    aliases = row.get("aliases")
    if aliases is not None and (not isinstance(aliases, list)
                                or any(not isinstance(a, str) for a in aliases)):
        return "aliases must be an array of strings"
    for field in ("name", "pronouns", "voice"):
        value = row.get(field)
        if value is not None and not isinstance(value, str):
            return f"{field} must be a string"
    forms = row.get("address_forms")
    if forms is not None and (not isinstance(forms, dict)
                              or any(not isinstance(k, str) or not isinstance(v, str)
                                     for k, v in forms.items())):
        return "address_forms must map strings to strings"
    return ""


def apply_updates(data: dict, updates: list, chapter_name: str,
                  g: dict | None = None,
                  max_updates: int = DEFAULT_MAX_UPDATES) -> tuple[dict, set[str], list[str]]:
    """Merge model proposals into the sheet; (data, modified sources, reasons).

    REPLACES entry dicts and never touches an entry no proposal names. An entry
    joins modified only when a field VALUE changed, so a verbatim re-emit is
    neither a modification nor a stamp. A malformed optional field on a kept
    entry is left as read unless the proposal itself supplies a well-formed
    value for it. Rows beyond max_updates are skipped with a reason.
    """
    if not isinstance(data, dict):
        return data, set(), ["sheet must be an object"]
    chars = data.setdefault("characters", [])
    if not isinstance(chars, list):
        return data, set(), ["characters must be an array"]
    if not isinstance(updates, list):
        return data, set(), ["updates must be an array"]
    try:
        cap = int(max_updates)
    except (TypeError, ValueError):
        cap = DEFAULT_MAX_UPDATES
    index = _first_index(chars)
    modified: set[str] = set()
    reasons: list[str] = []
    applied = 0
    for row in updates:
        if not isinstance(row, dict):
            reasons.append("row is not an object")
            continue
        source = _text(row.get("source"))
        if not source:
            reasons.append("row has no non-blank string source")
            continue
        if applied >= cap:
            reasons.append(f"{source}: over the per-chapter cap of {cap}")
            continue
        bad = _malformed_field(row)
        if bad:
            reasons.append(f"{source}: {bad}")
            continue
        i = index.get(source)
        old = chars[i] if i is not None else {}
        new = dict(old) if i is not None else _blank_entry(source, chapter_name)
        old_aliases = old.get("aliases")
        proposed_aliases = row.get("aliases")
        if isinstance(old_aliases, list):
            merged = list(old_aliases)
            for alias in proposed_aliases or []:
                if _text(alias) and alias not in merged:
                    merged.append(alias)
            if merged != old_aliases:
                new["aliases"] = merged
        elif proposed_aliases:
            new["aliases"] = [a for a in proposed_aliases if _text(a)]
        pronouns = _text(row.get("pronouns"))
        old_pronouns = _text(old.get("pronouns"))
        known = bool(old_pronouns) and old_pronouns.lower() != "unknown"
        if pronouns and not (pronouns.lower() == "unknown" and known) \
                and pronouns != old_pronouns:
            new["pronouns"] = pronouns
        voice = _text(row.get("voice"))
        if voice and voice[:VOICE_MAX] != _text(old.get("voice"))[:VOICE_MAX]:
            new["voice"] = voice[:VOICE_MAX]
        old_forms = old.get("address_forms")
        proposed_forms = row.get("address_forms")
        if isinstance(old_forms, dict):
            merged_forms = dict(old_forms)
            for target, form in (proposed_forms or {}).items():
                if _text(target) and _text(form):
                    merged_forms[target] = form
            if merged_forms != old_forms:
                new["address_forms"] = merged_forms
        elif proposed_forms:
            new["address_forms"] = {t: f for t, f in proposed_forms.items()
                                    if _text(t) and _text(f)}
        pinned = _pinned_name(g, source)
        proposed_name = _text(row.get("name"))
        if pinned and pinned != _text(old.get("name")):
            new["name"] = pinned
        elif not pinned and proposed_name and proposed_name != _text(old.get("name")):
            new["name"] = proposed_name
        if new == old:
            continue
        new["last_updated_chapter"] = chapter_name
        if i is None:
            chars.append(new)
            index[source] = len(chars) - 1
        else:
            chars[i] = new
        modified.add(source)
        applied += 1
    return data, modified, reasons


def save_diff(project_dir: Path, data: dict, before: dict[str, dict],
              modified: set[str]) -> list[str]:
    """Persist THIS stage's changes onto the CURRENT on-disk file; reason lines.

    Prints NOTHING. Re-reads RAW so entries read() dropped survive on disk. A
    concurrent manual edit wins even over an entry the stage touched, and a
    mid-chapter deletion is honoured rather than resurrected. Writes only when
    something changed. The file is re-read immediately before the write, so an
    edit landing between the first read and the write aborts the flush instead
    of being overwritten. A reason that names a source means that source was
    NOT written; a reason containing "wrote nothing" means nothing was written.
    """
    if not modified:
        return []
    path = project.paths(project_dir)["characters"]
    try:
        raw_text: str | None = path.read_text(encoding="utf-8-sig")
        raw = json.loads(raw_text)
    except FileNotFoundError:
        if before:
            return ["characters.json vanished mid-chapter - wrote nothing"]
        raw_text = None
        raw = empty()
    except (OSError, ValueError) as exc:
        return [f"characters.json unreadable ({exc}) - wrote nothing"]
    if not isinstance(raw, dict) or not isinstance(raw.get("characters"), list):
        return ["characters.json wrong-shaped at flush - wrote nothing"]
    fresh = raw["characters"]
    disk_index = _first_index(fresh)
    live: dict[str, dict] = {}
    for entry in _entries(data):
        live.setdefault(_key(entry), entry)
    reasons: list[str] = []
    changed = False
    for source in sorted(modified):
        entry = live.get(source)
        if entry is None:
            reasons.append(f"characters: {source} is no longer in the sheet - skipped")
            continue
        i = disk_index.get(source)
        if i is None:
            if source in before:
                reasons.append(f"characters: kept your deletion of {source}")
                continue
            fresh.append(entry)
            disk_index[source] = len(fresh) - 1
            changed = True
            continue
        disk_entry = fresh[i]
        baseline = before.get(source)
        if baseline is None:
            if disk_entry != entry:
                reasons.append(f"characters: kept your edit to {source}")
            continue
        if disk_entry != baseline:
            reasons.append(f"characters: kept your edit to {source}")
            continue
        if disk_entry != entry:
            fresh[i] = entry
            changed = True
    if changed:
        try:
            current: str | None = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            current = None
        except OSError as exc:
            return reasons + [f"characters.json unreadable at flush ({exc}) - wrote nothing"]
        if current != raw_text:
            return reasons + ["characters.json changed during the flush - wrote nothing"]
        raw["characters"] = fresh
        save(project_dir, raw)
    return reasons
