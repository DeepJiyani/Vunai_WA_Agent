# The browser worker (Phase 8): python -m app.browser_main, read-only browsing.
# Microsoft's Playwright image carries Chromium and its system libraries; its Playwright
# version must match uv.lock (1.66.0). fonts-noto-core adds Gujarati and Devanagari.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir "uv==0.13.*"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app

# Not root: Chromium and our code run as Playwright's own user.
USER pwuser
CMD ["/app/.venv/bin/python", "-m", "app.browser_main"]
