"""Review domain: advisory glossary quality review (glossary), the notes
audit tier (notes), the post-hoc report-driven fixer (fix), and the
speech/emphasis fidelity checks and findings record (findings).

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(review.glossary, review.notes, review.fix, review.findings); this facade is never a
call site.

Re-exports resolve lazily (PEP 562 module __getattr__): an eager facade
would import glossary/notes at package init, and both
name-bind fill/_lang_name from lib.pipeline at import time while pipeline
itself imports review.findings -- a circular import through a partially
initialized pipeline. Lazy resolution keeps package init
side-effect-free in every import order.
"""

from importlib import import_module

_SUBMODULES = ("glossary", "notes", "fix", "findings")

_REEXPORTS = {
    "review_glossary": "glossary",
    "write_report": "glossary",
    "apply_fixes": "glossary",
    "command_for_finding": "glossary",
    "review_notes": "notes",
    "audit_notes": "notes",
    "run_commands": "fix",
    "parse_report": "fix",
    "CHECKS": "findings",
    "CHECK_MEANING": "findings",
    "CHECK_TIER": "findings",
    "FIRING_CLASSES": "findings",
    "check_speech": "findings",
    "classify_finding": "findings",
    "refusal_findings": "findings",
    "report_findings": "findings",
    "feedback_lines": "findings",
    "speech_structure": "findings",
    "findings_path": "findings",
    "read_findings": "findings",
    "write_findings": "findings",
}

__all__ = sorted(_REEXPORTS)


def __getattr__(name: str):
    if name in _SUBMODULES:
        return import_module(f"{__name__}.{name}")
    target = _REEXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f"{__name__}.{target}"), name)


def __dir__() -> list[str]:
    return sorted(set(__all__) | set(_SUBMODULES) | set(globals()))
