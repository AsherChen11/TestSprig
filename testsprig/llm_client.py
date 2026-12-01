"""Model configuration and one-request test generation through the OpenAI SDK.

Nothing here runs at import time: environment variables, including
OPENAI_API_KEY, are read only inside the functions.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI, OpenAIError

from .contracts import GenerationResult, ModelConfig, TokenUsage

# Passed explicitly because the SDK rereads OPENAI_BASE_URL when given None,
# which would undo load_model_config's normalization of an empty value.
_DEFAULT_BASE_URL = "https://api.openai.com/v1"
# Provider messages may echo a (partially masked) key, e.g. "Incorrect API key provided: sk-...".
_KEY_PATTERN = re.compile(r"sk-\S+")


def load_model_config() -> ModelConfig:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    model = os.environ.get("TESTSPRIG_MODEL", "").strip()
    if not model:
        raise ValueError("TESTSPRIG_MODEL must name the model to use")
    base_url = os.environ.get("OPENAI_BASE_URL", "").strip() or None
    raw_timeout = os.environ.get("TESTSPRIG_MODEL_TIMEOUT_SECONDS", "").strip()
    try:
        timeout = float(raw_timeout) if raw_timeout else 60.0
    except ValueError:
        raise ValueError("TESTSPRIG_MODEL_TIMEOUT_SECONDS must be a number of seconds") from None
    # ModelConfig rejects nonpositive, infinite and NaN timeouts.
    return ModelConfig(model=model, base_url=base_url, request_timeout_seconds=timeout)


def generate_tests(*, prompt: str, config: ModelConfig) -> GenerationResult:
    start = time.perf_counter()
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return GenerationResult(
            test_code=None, error="OPENAI_API_KEY is not set; no request was made.",
            elapsed_seconds=time.perf_counter() - start,
            api_calls=0, usage=TokenUsage(input_tokens=0, output_tokens=0),
        )

    requested = False
    usage = TokenUsage()
    test_code: str | None = None
    try:
        client = OpenAI(
            api_key=api_key, base_url=config.base_url or _DEFAULT_BASE_URL,
            timeout=config.request_timeout_seconds, max_retries=0,
        )
        requested = True
        response = client.chat.completions.create(
            model=config.model, messages=[{"role": "user", "content": prompt}],
        )
        usage = _usage(response)
        choices = getattr(response, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None
        content = getattr(message, "content", None)
        # Some compatible servers return non-string content; treat it as no code.
        test_code = _strip_fences(content) if isinstance(content, str) else ""
        test_code = test_code or None
        error = None if test_code else "The model returned no test code."
    except (OpenAIError, ValueError) as exc:  # ValueError: a body that is not valid JSON
        test_code, error = None, _sanitize(f"{type(exc).__name__}: {exc}", api_key)

    if not requested:
        usage = TokenUsage(input_tokens=0, output_tokens=0)
    return GenerationResult(
        test_code=test_code, error=error, elapsed_seconds=time.perf_counter() - start,
        usage=usage, api_calls=1 if requested else 0,
    )


def _usage(response: object) -> TokenUsage:
    """Token counts the provider reported; a missing or malformed count stays unknown."""
    usage = getattr(response, "usage", None)
    counts = [getattr(usage, name, None) for name in ("prompt_tokens", "completion_tokens")]
    input_tokens, output_tokens = (n if type(n) is int and n >= 0 else None for n in counts)
    return TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens)


def _strip_fences(text: str) -> str:
    """Remove an opening and/or closing Markdown fence line around the reply, if present."""
    lines = text.strip().splitlines()
    # Models sometimes emit only one of the two fence lines.
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    code = "\n".join(lines)
    return code + "\n" if code.strip() else ""


def _sanitize(message: str, api_key: str) -> str:
    return _KEY_PATTERN.sub("[redacted]", message.replace(api_key, "[redacted]"))
