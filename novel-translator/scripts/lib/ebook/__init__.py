"""Ebook domain: EPUB3 export and epubcheck validation (epub), cover image
acquisition (cover), final translated-chapter assembly (assemble), and
background epub rebuild scheduling (autobuild).

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(ebook.epub, ebook.cover, ebook.assemble, ebook.autobuild); this facade is never a
call site.

Re-exports resolve lazily (PEP 562 module __getattr__): an eager facade
would import epub at package init, and epub imports
notes.tn, whose package init would eagerly import notes.recheck -- which
name-binds fill from lib.pipeline while pipeline itself imports
ebook.assemble and ebook.autobuild -- a circular import through a partially
initialized pipeline. Lazy resolution keeps package init
side-effect-free in every import order.

The assemble() function is deliberately NOT re-exported: the name belongs
to the ebook.assemble submodule, and a function re-export here would shadow
the package's submodule attribute, so 'from lib.ebook import assemble' would
bind the function and defining-submodule imports (the seam rule) would break.
Call assemble.assemble() on the module object.
"""

from importlib import import_module

_SUBMODULES = ("epub", "cover", "assemble", "autobuild")

_REEXPORTS = {
    "build": "epub",
    "run_epubcheck": "epub",
    "chapter_md_to_xhtml": "epub",
    "ensure_cover": "cover",
    "generate_cover": "cover",
    "scrape_image": "cover",
    "AutoBuildScheduler": "autobuild",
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
