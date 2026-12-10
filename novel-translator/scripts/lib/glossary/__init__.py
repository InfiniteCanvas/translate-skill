"""Glossary domain: term storage and lookup (store), source/translation
balance counting (balance), and whole-book glossary-drift verification
(verify).

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(glossary.store, glossary.balance, glossary.verify); this facade is never a
call site.

Re-exports resolve lazily (PEP 562 module __getattr__), the uniform facade
mechanism across the domain packages: package init stays side-effect-free
and cycle-safe in every import order, whichever submodule a caller imports
first.
"""

from importlib import import_module

_SUBMODULES = ("store", "balance", "verify")

_REEXPORTS = {
    "load": "store",
    "save": "store",
    "find": "store",
    "search": "store",
    "set_fields": "store",
    "merge_entries": "store",
    "retire": "store",
    "upsert": "store",
    "contextual": "store",
    "render_contextual": "store",
    "count_in_text": "store",
    "count_term_in_chapters": "store",
    "seed": "store",
    "load_catalogue": "store",
    "empty": "store",
    "unit_translation_warning": "store",
    "retired_sources": "store",
    "check": "balance",
    "verify_project": "verify",
    "investigate_faith": "verify",
    "declined_terms": "verify",
    "scan_chapter": "verify",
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
