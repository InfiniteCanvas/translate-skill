"""LLM domain: provider chat over the openai/anthropic wire protocols, the
retry policy and fatal-channel errors, model resolution and probing, JSON
extraction, and multi-model consensus.

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(llm.core, llm.errors, llm.retry, llm.openai_backend, llm.anthropic_backend,
llm.probe, llm.extract, llm.consensus); this facade is never a call site.

The probe() function is deliberately NOT re-exported: the name belongs to
the llm.probe submodule, and a function re-export here would shadow the
package's submodule attribute, so 'from lib.llm import probe' would bind
the function and defining-submodule imports (the seam rule) would break.
Call probe.probe() on the module object.
"""

from lib.llm.core import auth_headers, chat
from lib.llm.errors import LLMError, LLMExhausted, LLMFatal
from lib.llm.extract import extract_json
from lib.llm.probe import resolve_model
