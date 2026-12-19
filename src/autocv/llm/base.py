"""The interface every LLM backend implements.

The rest of the app only talks to this ``Provider`` protocol, never to an SDK
directly. That is what makes the model swappable: tailor.py calls
``provider.generate(...)`` and does not care whether Claude, OpenAI or the
offline stub answers.
"""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel

# T is "some Pydantic model class": generate() returns an instance of whatever
# schema it was given, so type checkers know generate(schema=TailoredCV)
# returns a TailoredCV.
T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Any failure talking to a model: auth, network, refusal, bad output."""


class Provider(Protocol):
    """A backend that returns a validated instance of ``schema``.

    A Protocol is structural typing: any class with these attributes and this
    method counts as a Provider, without inheriting from it.

    Implementations must use the provider's native structured-output support so
    the reply is guaranteed to match the schema.
    """

    name: str  # e.g. "anthropic"; shown in the CLI output
    model: str  # e.g. "claude-opus-5-5"

    def generate(self, *, system: str, user: str, schema: type[T]) -> T:
        """Send a system + user prompt; return the reply parsed as ``schema``."""
        ...
