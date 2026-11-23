"""Base interface and common result structures for AI integrations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AIGenerationResult:
    """Standardized output produced by any AI client implementation."""

    text: str
    provider: str
    model: str
    usage: dict[str, int] | None = None
    raw_response: dict[str, Any] | None = None


class BaseAIClient(ABC):
    """Minimal abstract base class for independent AI provider clients."""

    @abstractmethod
    async def generate_text(
        self,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Generate text asynchronously using the configured or explicitly specified model.

        Args:
            prompt: User prompt or instruction.
            model: Optional model identifier override.
            temperature: Optional sampling temperature.

        Returns:
            AIGenerationResult with normalized output and metadata.

        Raises:
            AppException / IntegrationError subclass on communication failure.
        """
        pass

    @abstractmethod
    async def check_connection(self) -> bool:
        """Perform a lightweight, non-blocking check to verify API connectivity and credentials.

        Returns:
            bool: True if connection check succeeds, False otherwise.
        """
        pass
