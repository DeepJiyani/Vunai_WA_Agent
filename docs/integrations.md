# API Integrations Guide

This document details configuration, authentication, and technical specifications for each external provider integrated into the modular backend.

---

## 1. Meta WhatsApp Business Cloud API

- **Client Class**: `WhatsAppClient` (`app/integrations/whatsapp_client.py`)
- **Transport**: Asynchronous HTTPX (`httpx.AsyncClient`)
- **Base URL**: `https://graph.facebook.com`
- **Configurable Version**: `META_GRAPH_API_VERSION` (default: `v22.0`)
- **Messages Endpoint**: `https://graph.facebook.com/{META_GRAPH_API_VERSION}/{WHATSAPP_PHONE_NUMBER_ID}/messages`

### Configuration Parameters
| Environment Variable | Description |
| :--- | :--- |
| `META_ACCESS_TOKEN` | System user access token with `whatsapp_business_messaging` permissions. |
| `META_GRAPH_API_VERSION` | Meta Graph API version string (e.g., `v22.0`). |
| `WHATSAPP_PHONE_NUMBER_ID` | Sender Phone Number ID from WhatsApp App Dashboard. |
| `WHATSAPP_ACCOUNT_ID` | WhatsApp Business Account ID (WABA ID). |
| `WHATSAPP_VERIFY_TOKEN` | Secret token configured in webhook dashboard for subscription verification. |
| `WHATSAPP_APP_SECRET` | App Secret used for HMAC-SHA256 signature verification (`X-Hub-Signature-256`). |

---

## 2. OpenAI API

- **Client Class**: `OpenAIClient` (`app/integrations/openai_client.py`)
- **SDK**: Official `openai.AsyncOpenAI`
- **Default Endpoint**: `https://api.openai.com/v1`

### Configuration Parameters
| Environment Variable | Description | Default |
| :--- | :--- | :--- |
| `OPENAI_API_KEY` | OpenAI API key (`sk-...`). | (Required) |
| `OPENAI_DEFAULT_MODEL` | Default model identifier for generation. | `gpt-4o-mini` |

---

## 3. Google Gemini API

- **Client Class**: `GeminiClient` (`app/integrations/gemini_client.py`)
- **SDK**: Official `google-genai` async client (`client.aio.models.generate_content`)
- **Typing**: `types.GenerateContentConfig`

### Configuration Parameters
| Environment Variable | Description | Default |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | Google Gemini API key (`AIzaSy...`). | (Required) |
| `GEMINI_DEFAULT_MODEL` | Default Gemini model identifier. | `gemini-2.5-flash` (Code default; set `gemini-3.8-flash` in `.env` for new API projects) |

> [!NOTE]
> Google AI Studio has retired `gemini-2.5-flash` for new projects. Configure `GEMINI_DEFAULT_MODEL=gemini-3.8-flash` in `.env` for live generation.

---

## 4. OpenRouter API

- **Client Class**: `OpenRouterClient` (`app/integrations/openrouter_client.py`)
- **Transport**: Asynchronous HTTPX (`httpx.AsyncClient`)
- **Attribution Headers**: `HTTP-Referer`, `X-Title`

### Configuration Parameters
| Environment Variable | Description | Default |
| :--- | :--- | :--- |
| `OPENROUTER_API_KEY` | OpenRouter API key (`sk-or-...`). | (Required) |
| `OPENROUTER_BASE_URL` | Base API URL. | `https://openrouter.ai/api/v1` |
| `OPENROUTER_DEFAULT_MODEL` | Default OpenRouter model identifier. | `meta-llama/llama-3.3-70b-instruct` |

---

## 5. NVIDIA NIM API

- **Client Class**: `NvidiaNimClient` (`app/integrations/nvidia_nim_client.py`)
- **SDK**: OpenAI-compatible `openai.AsyncOpenAI` configured with custom base URL.
- **Hosted Catalog URL**: `https://integrate.api.nvidia.com/v1`

### Configuration Parameters
| Environment Variable | Description | Default |
| :--- | :--- | :--- |
| `NVIDIA_API_KEY` | NVIDIA NIM API key (`nvapi-...`). | (Required) |
| `NVIDIA_NIM_BASE_URL` | Hosted API catalog endpoint. | `https://integrate.api.nvidia.com/v1` |
| `NVIDIA_NIM_DEFAULT_MODEL` | Default model identifier. | `meta/llama-3.3-70b-instruct` |

### Supported Models & Availability Notes
Model availability in NVIDIA NIM depends on your NVIDIA NGC account tier and active catalog endpoints. Examples include:
- `mistralai/mistral-large-4-1t-a52b`
- `google/gemma-3-12b-it` / `google/gemma-3-4b-it`
- `nvidia/nemotron-3.5-lightning-30b-a3b`
- `meta/llama-3.3-70b-instruct`

> [!NOTE]
> Specialized guardrail/embedding models (such as `nvidia/llama-3.1-nemoguard-8b-topic-control`) are not general-purpose chat completion models.

---

## 6. Anthropic Claude API

- **Client Class**: `ClaudeClient` (`app/integrations/claude_client.py`)
- **SDK**: Official `anthropic.AsyncAnthropic` (`client.messages.create`)
- **Connection Check**: `client.models.list(limit=1)`
- **Default Endpoint**: `https://api.anthropic.com`

### Configuration Parameters
| Environment Variable | Description | Default |
| :--- | :--- | :--- |
| `ANTHROPIC_API_KEY` | Anthropic API key (`sk-ant-...`). | (Required) |
| `ANTHROPIC_DEFAULT_MODEL` | Default Claude model identifier. | `claude-sonnet-5-5` |

> [!NOTE]
> Anthropic Python SDK v2+ removed legacy sampling parameters such as `temperature` on modern API versions (`2026-10-21+`). `ClaudeClient` accepts the unified `BaseAIClient.generate_text(..., temperature=...)` signature for interface compatibility and safely ignores `temperature` when calling Anthropic's Messages API.

---

## 7. Current Live-Testing Status

| Provider | Authentication | Generation | Notes |
| :--- | :--- | :--- | :--- |
| **OpenAI** | Verified | Verified | Tested with `gpt-4o-mini` (HTTP 200). |
| **Google Gemini** | Verified | Verified (via override) | `gemini-2.5-flash` deprecated for new users; `gemini-3.8-flash` verified (HTTP 200). |
| **NVIDIA NIM** | Verified | Unverified | API key & `/models` catalog verified; general-purpose chat generation unverified pending compatible chat model access on account. |
| **Anthropic Claude** | Pending | Pending | Integration implemented & unit tested with mocks; live testing pending API key configuration. |
| **OpenRouter** | Pending | Pending | Not yet configured in `.env`. |
| **WhatsApp Cloud API** | Pending | Pending | Not yet configured in `.env`. |

---

## Common Contract (`BaseAIClient`)

All AI clients (`OpenAIClient`, `GeminiClient`, `OpenRouterClient`, `NvidiaNimClient`, `ClaudeClient`) implement the unified contract in `app/integrations/base.py`:

```python
async def generate_text(
    prompt: str,
    model: str | None = None,
    temperature: float | None = None,
) -> AIGenerationResult: ...


async def check_connection() -> bool: ...
```
