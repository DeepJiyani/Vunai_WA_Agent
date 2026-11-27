"""Pydantic schemas for AI generation requests and responses."""

from typing import Any

from pydantic import BaseModel, Field


class AIGenerateRequest(BaseModel):
    """Request payload for text generation through an AI provider."""

    prompt: str = Field(
        ...,
        min_length=1,
        description="The input prompt or text instruction for the model.",
        examples=[
            "Explain the difference between synchronous and asynchronous programming in Python."
        ],
    )
    model: str | None = Field(
        default=None,
        description="Optional model override. If omitted, provider default model is used.",
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="Optional sampling temperature between 0.0 and 2.0.",
    )


class AIGenerateResponse(BaseModel):
    """Standardized response payload from AI text generation."""

    text: str = Field(description="The primary generated text content.")
    provider: str = Field(
        description=("The AI provider identifier (openai, gemini, openrouter, nvidia_nim, claude).")
    )
    model: str = Field(description="The exact model identifier used for generation.")
    usage: dict[str, int] | None = Field(
        default=None,
        description="Token usage breakdown if reported by the provider.",
    )
    raw_response: dict[str, Any] | None = Field(
        default=None,
        description="Optional raw provider metadata for debugging or diagnostics.",
    )
