"""``current_time``: the date and time where the user lives."""

from app.agent.registry import NoArgs, Tool, ToolContext, ToolOutput
from app.memory.summarizer import written_date


class CurrentTime(Tool[NoArgs]):
    name = "current_time"
    description = (
        "The current date, day of the week and time where the user lives. Use it when "
        "the exact time matters; the date and time at the end of the instructions may "
        "be a few minutes old."
    )
    args = NoArgs
    risk = "READ"
    timeout_s = 2.0

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        now = ctx.now
        clock_24, clock_12 = f"{now:%H:%M}", f"{now:%I:%M %p}".lstrip("0")
        return ToolOutput(
            payload={
                "date": written_date(now.date()),
                "time": clock_24,
                "time_12h": clock_12,
                "timezone": ctx.timezone,
            },
            checkable=(clock_24, clock_12, written_date(now.date())),
        )
