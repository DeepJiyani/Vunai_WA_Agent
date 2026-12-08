"""Model calls for chat turns: a few attempts, each through the shared limiter."""

from collections.abc import Awaitable, Callable

from app.bot.reply import BotReply, ReplyFailure
from app.core.exceptions import IntegrationError
from app.integrations.base import BaseAIClient
from app.integrations.llm_limiter import LimitedClient, LlmLimiter
from app.integrations.throttle import RateLimiter, call_with_retry

MODEL_ATTEMPTS = 3
RETRY_BASE_DELAY_S = 2.0  # then 4 s; a provider's "retry in N s" hint wins


def chat_client(client: BaseAIClient, limiter: LlmLimiter, user_id: int) -> LimitedClient:
    """The model client for one user's turn: chat priority, each call logged for them."""
    return LimitedClient(client, limiter, purpose="chat", user_id=user_id)


async def reply_with_retries(
    make_reply: Callable[[], Awaitable[BotReply]], *, attempts: int = MODEL_ATTEMPTS
) -> BotReply:
    """Run ``make_reply`` (one model attempt) up to ``attempts`` times.

    Retried: unusable answers (empty, blocked, cut off, wrong script), a 429 per
    minute, provider 5xx and network errors. Not retried: authentication and other
    4xx errors.

    Raises:
        DailyQuotaExhausted: the model's calls for today are used up
            (``DailyLimitReached`` says when they reset).
        The last error, after the last failed attempt.
    """
    return await call_with_retry(
        make_reply, RateLimiter(), attempts=attempts, base_delay=RETRY_BASE_DELAY_S
    )


def is_overload(exc: BaseException) -> bool:
    """Whether the provider could not be reached or was too busy to answer.

    Such a failure is worth another turn a little later. An unusable answer is not:
    the model did answer, and asking again later gives the same.
    """
    if isinstance(exc, ReplyFailure) or not isinstance(exc, IntegrationError):
        return False
    return exc.status_code == 429 or exc.status_code >= 500
