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
| `GEMINI_DEFAULT_MODEL` | Default Gemini model identifier. | `gemini-2.5-flash` |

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

### Supported Models (NVIDIA Hosted Catalog Examples)
- `meta/llama-3.3-70b-instruct`
- `meta/llama-3.1-70b-instruct`
- `mistralai/mistral-large-2-instruct`
- `nvidia/llama-3.1-nemotron-70b-instruct`
- `deepseek-ai/deepseek-r1`

---

## Common Contract (`BaseAIClient`)

All AI clients (`OpenAIClient`, `GeminiClient`, `OpenRouterClient`, `NvidiaNimClient`) implement the unified contract in `app/integrations/base.py`:

```python
async def generate_text(
    prompt: str,
    model: str | None = None,
    temperature: float | None = None,
) -> AIGenerationResult: ...


async def check_connection() -> bool: ...
```
