"""AI generation testing endpoints for OpenAI, Gemini, OpenRouter, NVIDIA NIM, and Claude."""

from fastapi import APIRouter, Body, Depends, Path

from app.api.dependencies import get_ai_service, require_admin
from app.schemas.ai import AIGenerateRequest, AIGenerateResponse
from app.schemas.common import StandardResponse
from app.services.ai_service import AIService

router = APIRouter(prefix="/ai", tags=["AI Integrations"])


@router.post(
    "/{provider}/generate",
    response_model=StandardResponse[AIGenerateResponse],
    dependencies=[Depends(require_admin)],
    summary="Generate Text via AI Provider",
    description=(
        "Executes text generation using the specified provider "
        "('openai', 'gemini', 'openrouter', 'nvidia_nim', 'claude'). "
        "Strictly delegates to the chosen provider without automatic fallback. "
        "Admin only: needs the X-Admin-Key header."
    ),
)
async def generate_text_endpoint(
    provider: str = Path(
        ...,
        description=(
            "Target AI provider identifier "
            "('openai', 'gemini', 'openrouter', 'nvidia_nim', or 'claude')"
        ),
        examples=["openai"],
    ),
    request: AIGenerateRequest = Body(
        ...,
        description="Prompt and optional model/temperature parameters",
    ),
    ai_service: AIService = Depends(get_ai_service),
) -> StandardResponse[AIGenerateResponse]:
    """Execute text generation against the specified provider."""
    result = await ai_service.generate_text(
        provider=provider,
        prompt=request.prompt,
        model=request.model,
        temperature=request.temperature,
    )

    response_data = AIGenerateResponse(
        text=result.text,
        provider=result.provider,
        model=result.model,
        usage=result.usage,
        raw_response=result.raw_response,
    )

    return StandardResponse(success=True, data=response_data)
