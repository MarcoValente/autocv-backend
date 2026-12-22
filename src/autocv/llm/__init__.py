"""Pluggable LLM backends, selected with a ``provider:model`` string.

Examples::

    anthropic:claude-opus-5-5
    anthropic:claude-fable-5-2
    openai:<any OpenAI model id>
    offline              # no LLM, full profile verbatim

To add a backend, implement ``Provider`` (see base.py) and register it in
``get_provider``.
"""

from __future__ import annotations

import os

from ..models import Profile
from .base import LLMError, Provider

DEFAULT_MODEL = "anthropic:claude-opus-5-5"
# Accepted reasoning-effort values (shared by the CLI and the HTTP API).
EFFORTS = ["low", "medium", "high", "xhigh", "max"]


def resolve_spec(spec: str | None) -> str:
    """Pick the model: explicit value, else $AUTOCV_MODEL, else the default.

    The CLI already does this through Click's `envvar=`; this keeps the same
    behaviour for code that calls get_provider() directly (e.g. a future UI).
    """
    return spec or os.environ.get("AUTOCV_MODEL") or DEFAULT_MODEL


def get_provider(spec: str | None, *, profile: Profile, effort: str | None = None) -> Provider:
    """Turn a "provider:model" string into a ready-to-use Provider object."""
    spec = resolve_spec(spec)
    # "anthropic:claude-opus-5-5" -> ("anthropic", "claude-opus-5-5").
    # "offline" has no colon, so model is "".
    provider, _, model = spec.partition(":")
    provider = provider.lower()

    # Each SDK is imported only when its provider is chosen, so e.g. a broken
    # or missing openai install doesn't stop the Claude path from working.
    if provider == "anthropic":
        from .anthropic_provider import AnthropicProvider

        return AnthropicProvider(model or "claude-opus-5-5", effort=effort or "high")
    if provider == "openai":
        # No default OpenAI model: model names change often, so ask for one.
        if not model:
            raise LLMError("Specify an OpenAI model, e.g. --model openai:<model-id>.")
        from .openai_provider import OpenAIProvider

        return OpenAIProvider(model, effort=effort)
    if provider == "offline":
        from .offline_provider import OfflineProvider

        return OfflineProvider(model or "verbatim", profile)
    raise LLMError(f"Unknown provider '{provider}'. Use anthropic, openai or offline.")


# The names other modules may import with `from autocv.llm import ...`.
__all__ = ["DEFAULT_MODEL", "EFFORTS", "LLMError", "Provider", "get_provider", "resolve_spec"]
