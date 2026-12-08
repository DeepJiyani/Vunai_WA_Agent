"""Structured logging configuration with sensitive data redaction."""

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Final

# Regex pattern to identify common API keys, tokens, and authorization headers
SENSITIVE_PATTERNS: Final[list[re.Pattern[str]]] = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]{10,}", re.IGNORECASE),
    re.compile(r"(sk-[A-Za-z0-9_\-]{20,})", re.IGNORECASE),
    re.compile(r"(AIzaSy[A-Za-z0-9_\-]{30,})", re.IGNORECASE),
    re.compile(r"(nvapi-[A-Za-z0-9_\-]{20,})", re.IGNORECASE),
    re.compile(
        r'(["\']?(?:api[_-]?key|access[_-]?token|app[_-]?secret)["\']?\s*[:=]\s*["\'])([^"\']+)(["\'])',
        re.IGNORECASE,
    ),
]


class RedactingFilter(logging.Filter):
    """Logging filter to mask sensitive API keys, secrets, and bearer tokens."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self.redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: self._sanitize_value(v) for k, v in record.args.items()}
            elif isinstance(record.args, tuple):
                record.args = tuple(self._sanitize_value(arg) for arg in record.args)
        return True

    @classmethod
    def redact(cls, text: str) -> str:
        """Replace detected sensitive sequences with [REDACTED]."""
        sanitized = text
        # Redact Bearer tokens
        sanitized = SENSITIVE_PATTERNS[0].sub(r"\1[REDACTED]", sanitized)
        # Redact sk- (OpenAI / OpenRouter) tokens
        sanitized = SENSITIVE_PATTERNS[1].sub(r"[REDACTED_KEY]", sanitized)
        # Redact Google API keys
        sanitized = SENSITIVE_PATTERNS[2].sub(r"[REDACTED_KEY]", sanitized)
        # Redact NVIDIA NIM API keys
        sanitized = SENSITIVE_PATTERNS[3].sub(r"[REDACTED_KEY]", sanitized)
        # Redact key-value pairs
        sanitized = SENSITIVE_PATTERNS[4].sub(r"\1[REDACTED]\3", sanitized)
        return sanitized

    @classmethod
    def _sanitize_value(cls, val: object) -> object:
        if isinstance(val, str):
            return cls.redact(val)
        return val


LOG_FILE_MAX_BYTES: Final[int] = 10 * 1024 * 1024
LOG_FILE_BACKUPS: Final[int] = 5


def setup_logging(level: str = "INFO", log_dir: str = "", file_name: str = "app.log") -> None:
    """Log to the console, and also to a rotating file when ``log_dir`` is set.

    Every handler gets the redacting filter, so keys never reach a log file either.
    """
    log_format = "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d - %(message)s"
    formatter = logging.Formatter(fmt=log_format, datefmt="%Y-%m-%d %H:%M:%S")

    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                Path(log_dir) / file_name,
                maxBytes=LOG_FILE_MAX_BYTES,
                backupCount=LOG_FILE_BACKUPS,
                encoding="utf-8",
            )
        )

    root_logger = logging.getLogger()
    root_logger.setLevel(level.upper())
    # Clear existing handlers to prevent duplicate lines
    for old in root_logger.handlers:
        old.close()
    root_logger.handlers.clear()
    for handler in handlers:
        handler.setFormatter(formatter)
        handler.addFilter(RedactingFilter())
        root_logger.addHandler(handler)

    # Silence overly verbose third-party loggers
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Get a named logger instance."""
    return logging.getLogger(name)
