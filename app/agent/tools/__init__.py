"""The tools of the agent, one module per topic."""

from app.agent.registry import Registry
from app.agent.tools.clock import CurrentTime


def default_registry() -> Registry:
    """The tools users get."""
    return Registry([CurrentTime()])
