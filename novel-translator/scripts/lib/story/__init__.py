"""Story domain: the rolling story-so-far recap (recap), one-time style
profile generation (profile), and preset translation style guides (styles).

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(story.recap, story.profile, story.styles); this facade is never a
call site.

Re-exports resolve lazily (PEP 562 module __getattr__): an eager facade
would import profile at package init, and profile
name-binds _lang_name/fill from lib.pipeline at import time while pipeline
itself imports story.recap and story.styles -- a circular import through a
partially initialized pipeline. Lazy resolution keeps package init
side-effect-free in every import order.
"""

from importlib import import_module

_SUBMODULES = ("recap", "profile", "styles")

_REEXPORTS = {
    "ensure_recap": "recap",
    "record_recap": "recap",
    "regenerate_recap": "recap",
    "load_state": "recap",
    "story_part": "recap",
    "generate_profile": "profile",
    "resolve_style": "styles",
    "list_styles": "styles",
    "load_style": "styles",
    "parse_style_file": "styles",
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
