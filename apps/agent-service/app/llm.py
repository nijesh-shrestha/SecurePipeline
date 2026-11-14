
"""AI wrapper for the agent service.

Gemini handles embeddings.
Groq handles chat completions.
"""

from __future__ import annotations

import os
from typing import Any

from google import genai
from google.genai import types
from groq import Groq

MODEL_EMBEDDING = "gemini-embedding-001"
MODEL_CHAT = os.getenv("MODEL_CHAT", "openai/gpt-oss-120b")
EMBEDDING_DIM = 768


class GeminiClient:
    """Shared AI client for embeddings and chat completions.

    The class name is preserved to avoid breaking existing imports.
    """

    def __init__(
        self,
        api_key: str | None = None,
        groq_api_key: str | None = None,
    ) -> None:
        gemini_key = api_key or os.getenv("GEMINI_API_KEY", "")
        groq_key = groq_api_key or os.getenv("GROQ_API_KEY", "")

        if not gemini_key:
            raise RuntimeError("GEMINI_API_KEY is not set")

        if not groq_key:
            raise RuntimeError("GROQ_API_KEY is not set")

        # Gemini client: embeddings only.
        self._client = genai.Client(api_key=gemini_key)

        # Groq client: chat completions.
        self._groq_client = Groq(api_key=groq_key)

    def embed(self, text: str) -> list[float]:
        """Return a 768-dimensional Gemini embedding."""

        result = self._client.models.embed_content(
            model=MODEL_EMBEDDING,
            contents=text,
            config=types.EmbedContentConfig(
                output_dimensionality=EMBEDDING_DIM
            ),
        )

        values = result.embeddings[0].values

        if len(values) != EMBEDDING_DIM:
            raise ValueError(
                f"Unexpected embedding dim {len(values)} "
                f"(expected {EMBEDDING_DIM})"
            )

        return values

    def chat(
        self,
        system_instruction: str,
        user_prompt: str,
        response_mime_type: str = "application/json",
        temperature: float = 0.2,
    ) -> str:
        """Generate a chat completion using Groq."""

        request = {
            "model": MODEL_CHAT,
            "messages": [
                {
                    "role": "system",
                    "content": system_instruction,
                },
                {
                    "role": "user",
                    "content": user_prompt,
                },
            ],
            "temperature": temperature,
        }

        # Preserve the existing JSON-output behavior.
        if response_mime_type == "application/json":
            request["response_format"] = {"type": "json_object"}

        response = self._groq_client.chat.completions.create(
            **request
        )

        return response.choices[0].message.content or ""


def build_rag_context(rules: list[dict[str, Any]]) -> str:
    """Render retrieved security rules into a compact prompt context block."""

    if not rules:
        return "(No matching security rules found in the knowledge base.)"

    lines = ["Relevant internal security policies / OWASP guidance:"]

    for rule in rules:
        similarity = rule.get("similarity", 0.0)

        lines.append(
            f"- [{rule['rule_title']}] (similarity {similarity:.2f})\n"
            f"  {rule['content']}"
        )

    return "\n".join(lines)
