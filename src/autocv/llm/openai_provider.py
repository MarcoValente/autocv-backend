"""OpenAI backend, using the official OpenAI Python SDK."""

from __future__ import annotations

import logging
import time

import openai

from .base import LLMError, T

log = logging.getLogger(__name__)


class OpenAIProvider:
    """OpenAI (or any OpenAI-compatible endpoint) via the official OpenAI SDK.

    Reads OPENAI_API_KEY. Set OPENAI_BASE_URL to target a compatible server
    (e.g. a local model) instead of api.openai.com.
    """

    name = "openai"

    def __init__(self, model: str, effort: str | None = None):
        self.model = model
        # None means "use the model's own default"; see generate().
        self.effort = effort
        # The SDK reads OPENAI_API_KEY and OPENAI_BASE_URL from the environment.
        self.client = openai.OpenAI()

    def generate(self, *, system: str, user: str, schema: type[T]) -> T:
        kwargs: dict = {}
        if self.effort:
            # Only reasoning models accept this; leave --effort unset otherwise.
            kwargs["reasoning"] = {"effort": self.effort}
        log.debug("OpenAI request: model=%s effort=%s", self.model, self.effort or "<model default>")
        started = time.perf_counter()
        try:
            # responses.parse is the Responses API with structured output:
            # the SDK converts the Pydantic class to a strict JSON schema and
            # parses the reply back into an instance of it.
            response = self.client.responses.parse(
                model=self.model,
                instructions=system,  # the system prompt
                input=user,
                text_format=schema,
                **kwargs,
            )
        # Most specific errors first, mirroring the Anthropic provider.
        except openai.AuthenticationError as exc:
            raise LLMError("OpenAI authentication failed. Set OPENAI_API_KEY.") from exc
        except openai.NotFoundError as exc:
            raise LLMError(f"Unknown OpenAI model: {self.model}") from exc
        except openai.APIStatusError as exc:
            raise LLMError(f"OpenAI API error ({exc.status_code}): {exc.message}") from exc
        except openai.APIConnectionError as exc:
            raise LLMError("Could not reach the OpenAI API.") from exc

        usage = response.usage
        log.debug(
            "OpenAI reply in %.1fs: status=%s, input_tokens=%s, output_tokens=%s",
            time.perf_counter() - started, response.status,
            getattr(usage, "input_tokens", "?"), getattr(usage, "output_tokens", "?"),
        )
        log.debug("Raw reply:\n%s", response.output_text)

        # output_parsed is None when the model refused or the reply was cut off.
        parsed = response.output_parsed
        if parsed is None:
            raise LLMError("OpenAI returned no parsed output (refusal or truncation).")
        return parsed
