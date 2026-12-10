"""Command implementations for the translate.py CLI, one module per command
family, plus shared support.

Facade re-exports for import convenience and API documentation only. Every
production caller (translate._build_parser's set_defaults) and every test
resolves cmd_* on the defining submodule object (commands.init, commands.run,
...); this facade is never a call site or a swap target.

Re-exports resolve lazily (PEP 562 module __getattr__), the uniform facade
mechanism across the domain packages: package init stays side-effect-free and
cycle-safe in every import order. The cmd_* re-export names cannot collide
with the submodule names (init, run, glossary, ...), so no re-export shadows
a submodule attribute.
"""

from importlib import import_module

_SUBMODULES = ("support", "init", "run", "glossary", "review", "verify",
               "notes", "voice", "status", "logs", "build", "maintenance")

_REEXPORTS = {
    "cmd_init": "init",
    "cmd_sync": "init",
    "cmd_sync_config": "init",
    "cmd_seed": "init",
    "cmd_migrate": "init",
    "cmd_translate": "run",
    "cmd_retry": "run",
    "cmd_mark": "run",
    "cmd_glossary": "glossary",
    "cmd_glossary_expand": "glossary",
    "cmd_glossary_context": "glossary",
    "cmd_review_fix": "review",
    "cmd_review_notes": "review",
    "cmd_review": "review",
    "cmd_verify": "verify",
    "cmd_tn": "notes",
    "cmd_recap": "notes",
    "cmd_profile": "voice",
    "cmd_styles": "voice",
    "cmd_status": "status",
    "cmd_logs": "logs",
    "cmd_build_epub": "build",
    "cmd_ping": "maintenance",
    "cmd_util": "maintenance",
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
