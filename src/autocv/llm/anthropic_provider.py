"""Claude backend, using the official Anthropic Python SDK."""

from __future__ import annotations

import logging
import time

import anthropic
from pydantic import ValidationError

from .base import LLMError, T

log = logging.getLogger(__name__)

# Models that accept the server-side refusal fallback (`fallbacks="default"`).
# On a safety-classifier decline the API re-runs the request on a fallback model
# inside the same call instead of returning nothing. Older models don't accept
# the parameter, so it is only sent for these.
_FALLBACK_MODELS = {
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
}
# The fallback feature is in beta and must be switched on with this header.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    """Claude via the official Anthropic SDK.

    Credentials resolve automatically: ANTHROPIC_API_KEY, or an
    `ant auth login` profile.
    """

    name = "anthropic"

    def __init__(self, model: str, effort: str = "high"):
        self.model = model
        # How hard the model thinks: low | medium | high | xhigh | max.
        # Higher is slower and costs more tokens but writes better CVs.
        self.effort = effort
        # No key passed in: the SDK finds credentials on its own (see above).
        self.client = anthropic.Anthropic()

    def generate(self, *, system: str, user: str, schema: type[T]) -> T:
        # Extra arguments only for models that support the refusal fallback.
        kwargs: dict = {}
        if self.model in _FALLBACK_MODELS:
            kwargs = {"betas": [_FALLBACK_BETA], "fallbacks": "default"}

        log.debug("Anthropic request: model=%s effort=%s", self.model, self.effort)
        started = time.perf_counter()
        try:
            # Streaming avoids HTTP timeouts on long, high-effort generations.
            # We don't display the tokens as they arrive; get_final_message()
            # waits for the stream to finish and returns the full reply.
            with self.client.beta.messages.stream(
                model=self.model,
                # Upper bound on reply length (thinking included), not a target.
                max_tokens=64000,
                # The model decides itself how much to reason before answering.
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort},
                # Structured output: the SDK turns the Pydantic class into a
                # JSON schema and the API guarantees the reply matches it.
                output_format=schema,
                system=system,
                messages=[{"role": "user", "content": user}],
                **kwargs,
            ) as stream:
                message = stream.get_final_message()
        # Most specific errors first, so each gets a useful message. The SDK
        # already retries transient failures (rate limits, 5xx) before raising.
        except anthropic.AuthenticationError as exc:
            raise LLMError(
                "Anthropic authentication failed. Run `ant auth login` or set "
                "ANTHROPIC_API_KEY."
            ) from exc
        except anthropic.NotFoundError as exc:
            raise LLMError(f"Unknown Anthropic model: {self.model}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error ({exc.status_code}): {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Could not reach the Anthropic API.") from exc

        usage = message.usage
        log.debug(
            "Anthropic reply in %.1fs: stop_reason=%s, input_tokens=%s, output_tokens=%s",
            time.perf_counter() - started, message.stop_reason,
            usage.input_tokens, usage.output_tokens,
        )

        # stop_reason says why the model stopped. Only "end_turn" means a
        # complete answer; check the failure cases before reading the content.
        if message.stop_reason == "refusal":
            category = getattr(message.stop_details, "category", None)
            raise LLMError(f"Model declined the request (category: {category}).")
        if message.stop_reason == "max_tokens":
            raise LLMError("Model output was truncated (max_tokens reached).")

        # The reply is a list of content blocks (thinking, text, ...). The JSON
        # is in the text blocks. If a fallback took over mid-stream, the
        # declined model's partial text comes before a "fallback" block, so
        # only the text after the last fallback block is the real answer.
        blocks = list(message.content)
        last_fb = max((i for i, b in enumerate(blocks) if b.type == "fallback"), default=-1)
        text = "".join(b.text for b in blocks[last_fb + 1 :] if b.type == "text")
        if last_fb >= 0:
            log.info("A fallback model answered after the first model declined.")
        log.debug("Raw reply:\n%s", text)

        # Parse and validate the JSON into the Pydantic class.
        try:
            return schema.model_validate_json(text)
        except ValidationError as exc:
            raise LLMError(f"Model returned invalid JSON for {schema.__name__}:\n{exc}") from exc
