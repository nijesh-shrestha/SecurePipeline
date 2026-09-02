"""Gemini wrapper for the agent service.

Thin adapter around the `google-genai` client that produces 768-dim
embeddings and chat completions. Keeping Gemini behind one module means the
ADK agents and worker share a single client, and swaps are localized on
framework/API instability (per the risks noted in PROJECT_PLAN.md).

Source of truth: API_and_Third_Party_Integration_List.md §3.
"""
from __future__ import annotations

import os
from typing import Any

from google import genai
from google.genai import types

MODEL_EMBEDDING = "text-embedding-004"
MODEL_CHAT = "gemini-2.0-flash"
EMBEDDING_DIM = 768

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")


class GeminiClient:
    def __init__(self, api_key: str | None = None) -> None:
        key = api_key or GEMINI_API_KEY
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        self._client = genai.Client(api_key=key)

    def embed(self, text: str) -> list[float]:
        """Return a 768-dim embedding for `text` (text-embedding-004)."""
        result = self._client.models.embed_content(
            model=MODEL_EMBEDDING,
            contents=text,
        )
        values = result.embeddings[0].values
        # Guard against unexpected dimensionality.
        if len(values) != EMBEDDING_DIM:
            raise RuntimeError(
                f"Unexpected embedding dim {len(values)} (expected {EMBEDDING_DIM})"
            )
        return list(values)

    def chat(
        self,
        system_instruction: str,
        user_prompt: str,
        response_mime_type: str = "application/json",
        temperature: float = 0.2,
    ) -> str:
        """Single-turn chat completion, defaulting to JSON output."""
        model = self._client.models.generate_content(
            model=MODEL_CHAT,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type=response_mime_type,
                temperature=temperature,
            ),
        )
        return model.text or ""


def build_rag_context(rules: list[dict[str, Any]]) -> str:
    """Render retrieved security rules into a compact prompt context block."""
    if not rules:
        return "(No matching security rules found in the knowledge base.)"
    lines = ["Relevant internal security policies / OWASP guidance:"]
    for r in rules:
        sim = r.get("similarity", 0.0)
        lines.append(
            f"- [{r['rule_title']}] (similarity {sim:.2f})\n"
            f"  {r['content']}"
        )
    return "\n".join(lines)
