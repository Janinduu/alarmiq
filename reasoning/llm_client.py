"""Vendor-neutral LLM client.

Gemini 2.5 Flash via Google AI Studio is the default (free tier). Claude can be
swapped in by setting `LLM_PROVIDER=claude` for the final demo recording — but
the code path is intentionally tiny so a future contributor can read the whole
file in a sitting.

Exposes one async function: `generate_structured(system_prompt, user_prompt, schema)`.
Returns a parsed dict matching `schema` (a JSON Schema dict). Raises `LLMError`
on transport, parse, or schema-violation failures so the caller can surface a
deterministic error to the MCP tool result.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from dotenv import load_dotenv

load_dotenv()  # picks up .env at process start

_LOGGER = logging.getLogger(__name__)

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").lower()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or ""
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY") or ""
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN") or ""
GITHUB_MODEL = os.getenv("GITHUB_MODEL", "openai/gpt-4o-mini")
GITHUB_BASE_URL = os.getenv("GITHUB_BASE_URL", "https://models.github.ai/inference")


class LLMError(RuntimeError):
    """Raised on any failure of the LLM round-trip (transport, parse, schema)."""


async def generate_structured(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    temperature: float = 0.1,
    max_output_tokens: int = 1500,
) -> dict[str, Any]:
    """Run an LLM call constrained to return a JSON object matching `schema`."""
    if LLM_PROVIDER == "claude":
        return await _claude_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )
    if LLM_PROVIDER == "github":
        return await _github_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )
    return await _gemini_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        schema=schema,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
    )


# ---- Gemini ------------------------------------------------------------------

async def _gemini_structured(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    temperature: float,
    max_output_tokens: int,
) -> dict[str, Any]:
    if not GEMINI_API_KEY:
        raise LLMError(
            "GEMINI_API_KEY is not set. Add it to .env. Get a free key at "
            "https://aistudio.google.com/apikey"
        )

    # Imported lazily so a broken Gemini install doesn't break Tools 1 & 2.
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        response_mime_type="application/json",
        response_schema=schema,
    )
    try:
        resp = await client.aio.models.generate_content(
            model=GEMINI_MODEL,
            contents=user_prompt,
            config=config,
        )
    except Exception as e:
        raise LLMError(f"Gemini call failed: {type(e).__name__}: {e}") from e

    text = (resp.text or "").strip()
    if not text:
        raise LLMError("Gemini returned an empty response.")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        _LOGGER.warning("Gemini returned non-JSON output: %r", text[:500])
        raise LLMError(f"Gemini returned non-JSON output: {e}") from e


# ---- Claude (optional, for final demo) ---------------------------------------

async def _claude_structured(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    temperature: float,
    max_output_tokens: int,
) -> dict[str, Any]:
    if not ANTHROPIC_API_KEY:
        raise LLMError("ANTHROPIC_API_KEY is not set; cannot use claude provider.")

    # Lazy import — keeps anthropic SDK optional at install time.
    try:
        from anthropic import AsyncAnthropic
    except ImportError as e:
        raise LLMError(
            "anthropic package not installed. Run `pip install anthropic` to enable claude provider."
        ) from e

    client = AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
    instruction = (
        f"{system_prompt}\n\n"
        "Return your answer as a single valid JSON object that matches this JSON Schema:\n"
        f"{json.dumps(schema, indent=2)}\n"
        "No prose outside the JSON."
    )
    try:
        resp = await client.messages.create(
            model=ANTHROPIC_MODEL,
            system=instruction,
            messages=[{"role": "user", "content": user_prompt}],
            max_tokens=max_output_tokens,
            temperature=temperature,
        )
    except Exception as e:
        raise LLMError(f"Claude call failed: {type(e).__name__}: {e}") from e

    raw = "".join(block.text for block in resp.content if hasattr(block, "text")).strip()
    raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        _LOGGER.warning("Claude returned non-JSON output: %r", raw[:500])
        raise LLMError(f"Claude returned non-JSON output: {e}") from e


# ---- GitHub Models (free tier via Azure AI Inference) ------------------------

async def _github_structured(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    temperature: float,
    max_output_tokens: int,
) -> dict[str, Any]:
    """OpenAI-compatible endpoint exposed by GitHub Models.

    Uses JSON mode (`response_format={"type": "json_object"}`) rather than strict
    schema because not every model on GitHub Models supports the `json_schema`
    response type yet. We embed the schema in the system instruction so the model
    knows the shape to hit.
    """
    if not GITHUB_TOKEN:
        raise LLMError(
            "GITHUB_TOKEN is not set. Create a fine-grained PAT with `Models: Read-only` "
            "permission at https://github.com/settings/personal-access-tokens/new and add to .env."
        )

    # Lazy import so a missing openai SDK only breaks the github provider, not
    # Gemini or Claude paths.
    from openai import AsyncOpenAI

    client = AsyncOpenAI(base_url=GITHUB_BASE_URL, api_key=GITHUB_TOKEN)
    instruction = (
        f"{system_prompt}\n\n"
        "Return your answer as a single valid JSON object that matches this JSON Schema:\n"
        f"{json.dumps(schema, indent=2)}\n"
        "No prose outside the JSON."
    )
    try:
        resp = await client.chat.completions.create(
            model=GITHUB_MODEL,
            messages=[
                {"role": "system", "content": instruction},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_output_tokens,
            response_format={"type": "json_object"},
        )
    except Exception as e:
        raise LLMError(f"GitHub Models call failed: {type(e).__name__}: {e}") from e

    if not resp.choices or not resp.choices[0].message.content:
        raise LLMError("GitHub Models returned an empty response.")

    raw = resp.choices[0].message.content.strip()
    raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        _LOGGER.warning("GitHub Models returned non-JSON output: %r", raw[:500])
        raise LLMError(f"GitHub Models returned non-JSON output: {e}") from e
