"""Notes domain: translator's-note deduplication, history and sidecar IO
(tn), and re-evaluation of notes on already-translated chapters (recheck).

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(notes.tn, notes.recheck); this facade is never a
call site.

Re-exports resolve lazily (PEP 562 module __getattr__): an eager facade
would import recheck at package init, and recheck
name-binds fill from lib.pipeline at import time while pipeline itself
imports notes.tn (and ebook.epub imports notes.tn) -- a circular import
through a partially initialized pipeline. Lazy resolution keeps package init
side-effect-free in every import order.
"""

from importlib import import_module

_SUBMODULES = ("tn", "recheck")

_REEXPORTS = {
    "process": "tn",
    "load_notes": "tn",
    "save_notes": "tn",
    "load_history": "tn",
    "recheck_chapters": "recheck",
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
