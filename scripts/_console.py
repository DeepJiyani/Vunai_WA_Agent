"""Console helpers shared by the developer scripts."""

import io
import sys


def use_utf8_console() -> None:
    """Make stdin/stdout UTF-8 so Gujarati and Hindi work in Windows terminals."""
    for stream in (sys.stdin, sys.stdout):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
