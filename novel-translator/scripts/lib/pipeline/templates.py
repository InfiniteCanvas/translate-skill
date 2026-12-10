"""Prompt-template resolution and prompt-frame rendering: the two-layer
project/skill overlay, the shipped-revision history, the gate-corpus cache,
and the background, feedback and neighbor frames.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Callable

from lib import project
from lib.errors import PipelineError
from lib.pipeline import util


LANG_NAMES: dict[str, str] = {
    "zh": "Chinese", "en": "English", "yue": "Cantonese", "ja": "Japanese",
    "ko": "Korean", "es": "Spanish", "fr": "French", "de": "German",
    "ru": "Russian", "pt": "Portuguese", "it": "Italian", "ar": "Arabic",
    "hi": "Hindi", "id": "Indonesian", "vi": "Vietnamese", "th": "Thai",
    "tr": "Turkish", "ms": "Malay", "km": "Khmer", "lo": "Lao", "my": "Burmese",
    "tl": "Tagalog", "nl": "Dutch", "pl": "Polish", "uk": "Ukrainian",
    "sv": "Swedish", "da": "Danish", "fi": "Finnish", "no": "Norwegian",
    "cs": "Czech", "el": "Greek", "he": "Hebrew", "hu": "Hungarian",
    "ro": "Romanian", "bg": "Bulgarian", "sr": "Serbian", "hr": "Croatian",
    "sk": "Slovak", "sl": "Slovenian",
}



def _lang_name(code: object) -> str:
    return LANG_NAMES.get(str(code).strip().lower(), str(code))



def fill(template_text: str, mapping: dict, template_name: str = "template") -> str:
    """Replace every "{{key}}" in template_text with str(mapping[key]).

    Raises PipelineError when the TEMPLATE itself contains a {{key}} missing
    from the mapping, so template typos fail fast instead of silently leaking
    into a prompt. The substituted output is deliberately NOT re-scanned: a
    literal {{...}} inside substituted values (glossary definitions, source
    lines) must pass through untouched.
    """
    missing = sorted(
        {
            key
            for key in (m.group(1) for m in util._KEY_RE.finditer(template_text))
            if key not in mapping and key.strip() not in mapping
        }
    )
    if missing:
        raise PipelineError(
            f"template {template_name}: unfilled placeholder(s): "
            + ", ".join("{{" + key + "}}" for key in missing)
        )

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in mapping:
            return str(mapping[key])
        return str(mapping[key.strip()])

    return util._KEY_RE.sub(_replace, template_text)



def _feedback_section(feedback: list[str], rejected_lines: list[str] | None,
                      lo: int = 0, hi: int | None = None) -> str:
    """Render the {{feedback_section}} block of the TRANSLATE prompt.

    Bullets-only when no gate-rejected translation exists (first attempt,
    or the failed gate was TRANSLATE itself with no earlier judged
    attempt). With one, the rejected translation is appended in the same
    numbered-line protocol as the source data, sliced to the chunk's
    half-open source range [lo, hi) so a chunked retry sees exactly the
    rejected lines corresponding to its input.
    """
    if not feedback:
        return ""
    bullets = "\n".join(f"- {item}" for item in feedback)
    if not rejected_lines:
        return (
            "NOTE: A previous translation attempt was rejected. "
            "Address every issue below and translate the entire chapter "
            "again from scratch:\n" + bullets
        )
    chunk = rejected_lines[lo:hi]
    numbered = json.dumps(
        [{"i": lo + j + 1, "t": ln} for j, ln in enumerate(chunk)],
        ensure_ascii=False,
    )
    return (
        "NOTE: A previous translation attempt was rejected. Address every "
        "issue below; your rejected attempt is reproduced after the feedback "
        "(same line numbers as the source data) - fix the flagged problems "
        "in it and return the full corrected translation:\n"
        + bullets
        + "\n[Rejected Previous Attempt]\n" + numbered
    )



def background_section(*parts: str) -> str:
    """Render the Hy-MT2 [Background Information] frame; empty when there
    is nothing to say (keeps templates clean for unprofiled projects).
    Parts order: novel background, rolling story recap, the caller's extra
    (neighbor block, the chunk-tail continuity note) and finally the
    contextual [Character Voices] block, so the recap reaches every prompt
    that fills {{background_section}}. Parts are used verbatim --
    nothing is stripped here (story.recap returns recaps unstripped, and a
    .strip() inside would change prompt bytes); empty parts drop out."""
    kept = [p for p in parts if p]
    if not kept:
        return ""
    return "[Background Information]\n" + "\n".join(kept) + "\n"



def _neighbor_body(paths: dict, name: str, side: str) -> str | None:
    """A neighbor chapter's body from `paths[side]`, frontmatter dropped so
    neighbors ship as bare prose; None when the file is missing, unreadable
    or empty -- reference context must never fail a chapter."""
    try:
        _, body = project.read_chapter(Path(paths[side]) / name)
    except Exception:
        return None
    return body.strip() or None



def build_neighbor_section(paths: dict, manifest: list[dict], file: str,
                           cfg: dict) -> str:
    """The [Reference Chapters] block: the nearest configured neighbors of
    `file` in manifest order (context_prev_chapters predecessors,
    context_next_chapters successors), each carrying its source body and,
    when a translation exists, its translated body alongside it. A part of
    the [Background Information] frame on the TRANSLATE and FAITH prompts;
    "" when both counts are 0, when `file` is absent from the manifest, or
    when no neighbor qualifies. Translations may be missing mid-pass (the
    range runs sequentially, so only chapter 1 and force-reverted runs hit
    that on the previous side); every miss degrades to the source side or
    drops out silently."""
    prev_n = max(0, int(util._cfg_value(cfg, "context_prev_chapters")))
    next_n = max(0, int(util._cfg_value(cfg, "context_next_chapters")))
    if not prev_n and not next_n:
        return ""
    ordered = sorted(manifest, key=lambda e: int(e.get("order", 0)))
    idx = next((i for i, e in enumerate(ordered) if e.get("file") == file), None)
    if idx is None:
        return ""
    parts: list[str] = [
        "[Reference Chapters]\n"
        "The neighboring chapters below are reference context ONLY - do NOT "
        "translate or retranslate them; translate only the numbered lines in "
        "the Source Data section."
    ]
    for label, entries in (
        ("Previous", reversed(ordered[max(0, idx - prev_n):idx])),
        ("Next", ordered[idx + 1:idx + 1 + next_n]),
    ):
        for entry in entries:
            name = entry.get("file")
            if not isinstance(name, str) or not name:
                continue
            body = _neighbor_body(paths, name, "source")
            if body is None:
                continue
            parts.append(f"--- {label} chapter (source) ---\n{body}")
            translated = _neighbor_body(paths, name, "translated")
            if translated is not None:
                parts.append(f"--- {label} chapter (translation) ---\n{translated}")
    if len(parts) == 1:
        return ""
    return "\n".join(parts)


_SKILL_TEMPLATES = Path(__file__).resolve().parent.parent.parent.parent / "assets" / "templates"


HISTORY_FILE = ".history.json"



def _shipped_revisions(name: str) -> set[str]:
    """Every sha256 the skill has ever shipped for `name`, read from
    assets/templates/.history.json.

    An absent, unreadable or malformed history file classifies NOTHING: an
    unknown hash stays a customization and keeps winning, which is the
    pre-overlay behaviour, so a broken file degrades to "no fall-through"
    rather than to "everything is a leftover"."""
    path = _SKILL_TEMPLATES / HISTORY_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    revisions = data.get(name)
    if not isinstance(revisions, list):
        return set()
    return {str(rev) for rev in revisions}



def _is_shipped_leftover(path: Path, name: str) -> bool:
    """True when `path`'s bytes are byte-identical to a revision the skill has
    shipped for `name` -- an unmodified copy the project never edited.

    Hashing raw bytes is what makes the classification honest: a project file
    a human touched differs, however slightly, and then keeps winning. A file
    that cannot be read is never treated as a leftover."""
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return False
    return digest in _shipped_revisions(name)



def _load_template(templates_dir: Path, name: str, *,
                   error: Callable[[str], Exception] = PipelineError) -> str:
    """Resolve one prompt template through the two-layer overlay: the project's
    templates/ wins, the skill's shipped assets/templates/ is the base.

    A project file falls through to the shipped copy when it is MISSING, or
    when its bytes are byte-identical to a revision the skill has shipped --
    an unmodified leftover from the era when `init` copied templates into every
    project. That second case is what lets a shipped prompt improvement reach
    an existing project: the copy is provably not the author's, so the skill's
    current text is the one they meant to run. Any other difference is a
    customization and always wins."""
    path = templates_dir / name
    if not path.is_file() or _is_shipped_leftover(path, name):
        path = _SKILL_TEMPLATES / name
    if not path.is_file():
        raise error(f"missing template: {name} (looked in {templates_dir} and {_SKILL_TEMPLATES})")
    return path.read_text(encoding="utf-8-sig")


_GATE_CORPUS: dict[Path, str] = {}



def _gate_corpus(project_dir: Path) -> str:
    """All discovered source-chapter bodies joined on newlines (cached)."""
    key = Path(project_dir).resolve()
    if key not in _GATE_CORPUS:
        _GATE_CORPUS[key] = "\n".join(
            project.read_chapter(c.path)[1]
            for c in project.discover(project_dir)
        )
    return _GATE_CORPUS[key]
