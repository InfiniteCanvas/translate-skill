"""Notes domain: translator's-note deduplication, history and sidecar IO
(tn), and re-evaluation of notes on already-translated chapters (recheck).

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(notes.tn, notes.recheck); this facade is never a
call site.

Re-exports resolve lazily (PEP 562 module __getattr__), the uniform facade
mechanism across the domain packages: package init stays side-effect-free
and cycle-safe in every import order, whichever submodule a caller imports
first.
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
