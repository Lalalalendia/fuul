"""Lazy public exports for translation API handlers."""
from __future__ import annotations

import importlib

_HANDLER_IMPORTS = {
    "BrowserApiHandler": ".browser",
    "DryRunApiHandler": ".dry_run",
    "GeminiApiHandler": ".gemini",
    "HuggingFaceApiHandler": ".huggingface",
    "LocalApiHandler": ".local",
    "OpenRouterApiHandler": ".openrouter",
}

__all__ = list(_HANDLER_IMPORTS)


def __getattr__(name: str):
    module_name = _HANDLER_IMPORTS.get(name)
    if module_name is None:
        raise AttributeError(name)
    module = importlib.import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value
