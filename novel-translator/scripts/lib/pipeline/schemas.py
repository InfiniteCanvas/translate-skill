"""The JSON schemas the pipeline's model calls validate against. The
FAITH verdict schema draws its issue enums from patching's severity and
category vocabularies.
"""

from __future__ import annotations

from typing import Any

from lib.notes import tn
from lib.pipeline import patching


TRANSLATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"i": {"type": "integer"}, "t": {"type": "string"}},
                "required": ["i", "t"],
            },
        },
    },
    "required": ["title", "lines"],
}


TERMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "variants": {"type": "array", "items": {"type": "string"}},
                    "translation": {"type": "string"},
                    "definition": {"type": "string"},
                    "context": {"type": "string"},
                    "category": {"type": "string"},
                },
                "required": ["source", "variants", "translation", "definition", "category"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["terms"],
    "additionalProperties": False,
}


CHARACTER_UPDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "updates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "name": {"type": "string"},
                    "pronouns": {"type": "string"},
                    "voice": {"type": "string"},
                    "address_forms": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                },
                "required": ["source"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["updates"],
    "additionalProperties": False,
}


VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["SUCCESS", "FAILURE"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line": {"type": "integer"},
                    "severity": {"type": "string", "enum": list(patching.ISSUE_SEVERITIES)},
                    "category": {"type": "string", "enum": list(patching.ISSUE_CATEGORIES)},
                    "reason": {"type": "string"},
                },
                "required": ["line", "severity", "category", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["verdict", "reasons", "issues"],
    "additionalProperties": False,
}


LEGACY_VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["SUCCESS", "FAILURE"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "reasons"],
    "additionalProperties": False,
}


PATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"i": {"type": "integer"}, "t": {"type": "string"}},
                "required": ["i", "t"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["lines"],
    "additionalProperties": False,
}


NOTES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "notes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line": {"type": "integer"},
                    "term": {"type": "string"},
                    "note": {"type": "string"},
                    "category": {"type": "string", "enum": list(tn.NOTE_CATEGORIES)},
                    "threshold": {"type": "string", "enum": ["high", "low"]},
                },
                "required": ["line", "term", "note"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["notes"],
    "additionalProperties": False,
}


MERGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "source": {"type": "string"},
        "translation": {"type": "string"},
        "definition": {"type": "string"},
        "context": {"type": "string"},
        "category": {"type": "string"},
    },
    "required": ["source", "translation", "definition", "category"],
    "additionalProperties": False,
}


CONTEXTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "contexts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "context": {"type": "string"},
                },
                "required": ["source", "context"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["contexts"],
    "additionalProperties": False,
}


CLEANUP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "keep": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["source", "keep", "reason"],
            },
        }
    },
    "required": ["decisions"],
}
