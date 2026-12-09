"""Runs the real worker (python -m app.worker_main) as a separate process for tests.

The process gets its whole configuration from environment variables, which win over
``.env``: the test database and schema, the fake model, and the stand-in Meta server.
"""

import asyncio
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from app.core.crash_points import CRASH_EXIT_CODE
from tests.support.chat import until

ROOT = Path(__file__).resolve().parents[2]
START_TIMEOUT_S = 60.0


@dataclass
class WorkerProcess:
    database_url: str  # with ?search_path=<the test's schema>,public
    meta_url: str
    log_file: Path
    script: Path | None = None  # the fake model's answers by step (FAKE_LLM_SCRIPT)

    def _env(self) -> dict[str, str]:
        return {
            **os.environ,
            "FAKE_LLM_SCRIPT": str(self.script) if self.script else "",
            "ENVIRONMENT": "development",
            "DATABASE_URL": self.database_url,
            "LLM_PROVIDER": "fake",
            "WHATSAPP_DRY_RUN": "false",
            "META_GRAPH_BASE_URL": self.meta_url,
            "META_ACCESS_TOKEN": "test-token",
            "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
            "WHATSAPP_APP_SECRET": "test-app-secret",
            "WHATSAPP_VERIFY_TOKEN": "test-verify-token",
            "ADMIN_API_KEY": "",
            "DATA_HASH_KEY": "test-data-hash-key-" * 2,
            "LOG_DIR": "",
            "LOG_LEVEL": "INFO",
            "CHAT_QUIET_SECONDS": "0",
        }

    def _start(self, *args: str) -> subprocess.Popen[bytes]:
        log = self.log_file.open("ab")
        try:
            return subprocess.Popen(
                [sys.executable, "-m", "app.worker_main", *args],
                cwd=ROOT,
                env=self._env(),
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        finally:
            log.close()  # the child keeps its own handle

    def output(self) -> str:
        return self.log_file.read_text(encoding="utf-8", errors="replace")[-3000:]

    async def crash_at(self, point: str) -> None:
        """Run the worker until it dies at ``point``."""
        process = self._start("--crash-at", point)
        try:
            code = await asyncio.to_thread(process.wait, START_TIMEOUT_S)
        finally:
            process.kill()
        assert code == CRASH_EXIT_CODE, f"worker exited with {code}:\n{self.output()}"

    async def run_until(
        self, condition: Callable[[], Awaitable[bool]], *, then_seconds: float = 0
    ) -> None:
        """Run the worker until ``condition`` holds, and ``then_seconds`` longer; then kill it."""
        process = self._start()
        try:
            await until(condition, timeout=START_TIMEOUT_S)
            await asyncio.sleep(then_seconds)
            assert process.poll() is None, f"worker stopped by itself:\n{self.output()}"
        finally:
            process.kill()
            await asyncio.to_thread(process.wait, 10)
