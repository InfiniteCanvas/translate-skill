"""Staged, resumable translation pipeline for novel chapters.

Per-chapter stages: TRANSLATE -> VALIDATE -> BALANCE -> FAITH -> PATCH ->
GLOSSARY_EXPAND -> CHARACTER_UPDATE -> TN_GENERATE -> TN_DEDUP -> ASSEMBLE.
Glossary expansion runs only after the faithfulness gate accepts the
translation, so terms from rejected attempts never enter the glossary;
drift-signal retirements decided in BALANCE are likewise applied only on the
accepted attempt. CHARACTER_UPDATE is advisory: one extraction call merges
into the project's characters.json, and a failure there never costs a chapter.

PATCH runs only on a FAITH rejection whose defects are confined to a few
line-anchored issues (patching._select_patch_targets): it re-translates just those
lines against read-only context, splices them into the draft, and re-enters
at VALIDATE, so the patched chapter is re-verified whole. Anything the
selector cannot target safely, and every patch that fails, falls back to the
full-chapter retry. The patch budget (patch_max_attempts) is per full
TRANSLATE attempt: a running chapter resets it in the shared failure tail,
and a state loaded at TRANSLATE starts with it at zero.

Progress is persisted in draft/<stem>.state.json after every stage, so an
interrupted chapter resumes at the failed stage instead of restarting, and a
failed attempt re-runs TRANSLATE with the accumulated reviewer feedback.
Inside TRANSLATE the persistence is per chunk: validated part translations
append to the state's "chunks" list as they complete (deterministic
token-budget packing keeps the bounds stable across resumes), so a crash or
Ctrl-C loses at most the in-flight part.

Two FAITH-rejection findings are structural -- no retranslation can satisfy
them, because the constraint they collide with travels with the glossary
entry, not with the attempt -- and the retry loop treats them differently
from an ordinary rejection (growth._handle_overbind):

- Glossary over-binding, confirmed by the stage-2 investigation
  (glossary.verify.investigate_faith on the glossary_overbind.md rubric) with a
  "retire" action: the entry is retired on the spot and the retry translates
  against the corrected glossary. One fix-retry is granted past
  max_attempts per chapter, so a fix applied on the last attempt still gets
  a fair test.
- A compliance oscillation ("term whipsaw"): the review demanded a term's
  canonical rendering, then failed the attempt that rendered it, then
  failed the attempt that declined it again. The attempt history in
  state["term_declines"] makes that sawtooth free to detect; the chapter
  stops immediately and goes to needs-review with the adjudication
  diagnosis, because two authorities disagree about the referent and only
  a human (or a glossary edit) can settle it.

Cross-chapter context beyond the glossary: a rolling story-so-far recap
(story_state.json, one <= 120-word entry per chapter maintained by story.recap)
rides the [Background Information] frame into every prompt that fills
{{background_section}} -- TRANSLATE, FAITH, and TN_GENERATE.

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(pipeline.chat, pipeline.util, pipeline.state, pipeline.templates,
pipeline.chunking, pipeline.patching, pipeline.schemas, pipeline.events,
pipeline.chapter, pipeline.context, pipeline.stages, pipeline.growth); this
facade is never a call site.

Re-exports resolve lazily (PEP 562 module __getattr__), the uniform facade
mechanism across the domain packages: package init stays side-effect-free
and cycle-safe in every import order. PipelineError resolves to
lib.errors.PipelineError -- the same class object the leaves raise,
preserving the identity the fatal-channel tests assert. No re-export name
collides with a submodule name, so none is omitted.
"""

from importlib import import_module

_SUBMODULES = ("chat", "util", "state", "schemas", "templates", "chunking", "patching", "events", "chapter", "context", "stages", "growth")

_REEXPORTS = {
    "CHARACTER_UPDATE_SCHEMA": "schemas",
    "CLEANUP_SCHEMA": "schemas",
    "CONTEXTS_SCHEMA": "schemas",
    "HISTORY_FILE": "templates",
    "ISSUE_CATEGORIES": "patching",
    "ISSUE_SEVERITIES": "patching",
    "LANG_NAMES": "templates",
    "LEGACY_VERDICT_SCHEMA": "schemas",
    "MERGE_SCHEMA": "schemas",
    "MIN_TRANSLATOR_MAX_TOKENS": "chunking",
    "NOTES_SCHEMA": "schemas",
    "PATCH_ESCALATION_REASONS": "patching",
    "PATCH_SCHEMA": "schemas",
    "STAGES": "chapter",
    "STATE_VERSION": "state",
    "TERMS_SCHEMA": "schemas",
    "TRANSLATION_SCHEMA": "schemas",
    "VERDICT_SCHEMA": "schemas",
    "_GATE_CORPUS": "templates",
    "_KEY_RE": "util",
    "_SKILL_TEMPLATES": "templates",
    "_TOKEN_CAP_WARNED": "chunking",
    "_apply_glossary_proposal": "growth",
    "_build_patch_windows": "patching",
    "_cfg_value": "util",
    "_chat": "chat",
    "_check_patch_response": "patching",
    "_check_translator_caps": "chunking",
    "_cited_lines": "chunking",
    "_contested_term": "growth",
    "_escalated_cap": "chunking",
    "_feedback_section": "templates",
    "_gate_corpus": "templates",
    "_glossary_terms_snapshot": "growth",
    "_is_count": "util",
    "_lang_name": "templates",
    "_line_output_cost": "chunking",
    "_load_template": "templates",
    "_notes_report_line": "events",
    "_pack_chunks": "chunking",
    "_patch_max_tokens": "chunking",
    "_record_term_declines": "growth",
    "_render_patch_issues": "patching",
    "_render_patch_windows": "patching",
    "_save_glossary_changes": "growth",
    "_select_patch_targets": "patching",
    "_shipped_revisions": "templates",
    "_valid_patch_job": "patching",
    "apply_contexts": "growth",
    "background_section": "templates",
    "build_neighbor_section": "templates",
    "expand_glossary_terms": "growth",
    "fill": "templates",
    "glossary_context_context": "growth",
    "glossary_expand_context": "growth",
    "load_state": "state",
    "parse_range": "util",
    "pending_context_terms": "growth",
    "run_chapter": "chapter",
    "run_range": "chapter",
    "save_state": "state",
}

__all__ = sorted(set(_REEXPORTS) | {"PipelineError"})


def __getattr__(name: str):
    if name in _SUBMODULES:
        return import_module(f"{__name__}.{name}")
    if name == "PipelineError":
        return import_module("lib.errors").PipelineError
    target = _REEXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f"{__name__}.{target}"), name)


def __dir__() -> list[str]:
    return sorted(set(__all__) | set(_SUBMODULES) | set(globals()))
