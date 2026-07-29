"""LLM-generated spending insights for ExpenseFlow.

Summarises a batch of expenses and asks Claude to return a strict JSON object
with a ``summary`` string and a ``bullets`` array of exactly three strings. The
Anthropic API key is read from the ``ANTHROPIC_API_KEY`` environment variable
(loaded via python-dotenv). The model response is parsed with ``json.loads`` and
shape-validated; on a parse/validation failure the call is retried once, and any
persistent API, network, or parsing failure is logged and degraded to a safe
fallback object so callers never see an exception.
"""

from __future__ import annotations

import json
import logging

import anthropic
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

_MODEL = "claude-sonnet-4-6"
_MAX_TOKENS = 256
_MAX_ATTEMPTS = 2  # one initial call plus one retry
_SYSTEM = "Respond with JSON only. No prose, no code fences."
_FALLBACK_SUMMARY = "Insights are unavailable right now. Please try again later."


def _fallback() -> dict[str, object]:
    """Return a fresh safe default object matching the expected shape."""
    return {"summary": _FALLBACK_SUMMARY, "bullets": []}


def _extract_json(text: str) -> str:
    """Return the substring from the first ``{`` to the last ``}``.

    The model is instructed to emit bare JSON, but it frequently wraps the
    object in a Markdown code fence (```json ... ```) or adds a stray line of
    prose, which makes ``json.loads`` fail at char 0. Slicing to the outermost
    braces tolerates that wrapping without a regex; the extracted text is still
    parsed by ``json.loads`` and shape-checked by ``_valid_shape``.
    """
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def _valid_shape(obj: object) -> bool:
    """Return ``True`` if ``obj`` is ``{"summary": str, "bullets": [str, str, str]}``."""
    return (
        isinstance(obj, dict)
        and isinstance(obj.get("summary"), str)
        and isinstance(obj.get("bullets"), list)
        and len(obj["bullets"]) == 3
        and all(isinstance(bullet, str) for bullet in obj["bullets"])
    )


def _summarise(expenses: list[dict]) -> str:
    """Build a compact one-line-per-expense summary for the prompt.

    Uses the base-currency minor amount, category, and approval status — the
    fields relevant to spending patterns. Missing fields degrade to ``unknown``
    rather than raising, since the summary is best-effort context for the model.
    """
    lines = []
    for expense in expenses:
        amount = expense.get("amount_base_minor", "unknown")
        category = expense.get("category", "unknown")
        status = expense.get("status", "unknown")
        lines.append(f"- {amount} base minor units | {category} | {status}")
    return "\n".join(lines)


def generate_insight(expenses: list[dict]) -> dict[str, object]:
    """Return a JSON insight object for the given expenses.

    Calls the Anthropic Messages API with a compact summary of each expense
    (``amount_base_minor``, ``category``, ``status``) and asks for a strict JSON
    object: ``{"summary": <string>, "bullets": [<string>, <string>, <string>]}``.
    The response is parsed with ``json.loads`` and shape-validated; a parse or
    validation failure triggers one retry. On persistent API, network, or parse
    failure the error is logged and a safe fallback object is returned instead.
    """
    if not expenses:
        return {"summary": "No expenses to analyse yet.", "bullets": []}

    summary = _summarise(expenses)
    prompt = (
        "Here is a list of expenses, one per line, formatted as "
        "'<amount in base minor units> | <category> | <approval status>':\n\n"
        f"{summary}\n\n"
        "Return a JSON object with exactly two keys: "
        '"summary" (a one-sentence string overview of the spending) and '
        '"bullets" (an array of exactly three short one-sentence insight strings).'
    )

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            client = anthropic.Anthropic()
            response = client.messages.create(
                model=_MODEL,
                max_tokens=_MAX_TOKENS,
                system=_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = "".join(
                block.text for block in response.content if block.type == "text"
            ).strip()
            parsed = json.loads(_extract_json(raw))
            if _valid_shape(parsed):
                return {"summary": parsed["summary"], "bullets": parsed["bullets"]}
            logger.warning(
                "Insight response had unexpected shape (attempt %d/%d): %r",
                attempt,
                _MAX_ATTEMPTS,
                raw,
            )
        except (anthropic.APIError, anthropic.APIConnectionError) as exc:
            logger.error(
                "Insight API call failed (attempt %d/%d): %s",
                attempt,
                _MAX_ATTEMPTS,
                exc,
            )
        except json.JSONDecodeError as exc:
            logger.warning(
                "Insight response was not valid JSON (attempt %d/%d): %s",
                attempt,
                _MAX_ATTEMPTS,
                exc,
            )

    return _fallback()
