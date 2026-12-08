# Gemini models, free-tier limits and model-call budgets

This file is the reference for every gate that needs the real model. Gate runs are sized to the daily limits below and may be spread over several days. Update it whenever a model, a limit or a model role changes.

## 1. Model per role

Set in `.env`; each role is one line, so changing a model is a config change.

| Role | Setting | Model now | Used from |
|---|---|---|---|
| Agent (chat, tool calls) | `AGENT_MODEL` | `gemini-3.5-flash-lite` | Phase 1 |
| Utility (summaries, fact extraction) | `UTILITY_MODEL` | `gemini-3.5-flash-lite` | Phase 2 |
| Firewall (reads outside content) | `FIREWALL_MODEL` | `gemini-3.5-flash-lite` | Phase 5 |
| Browser sub-agent | `BROWSER_MODEL` | `gemini-3.5-flash-lite` | Phase 8 |
| Embeddings | (Phase 2 setting) | `gemini-embedding-001`, 3072 dimensions | Phase 2 |

## 2. Free-tier limits

**To fill in from AI Studio** (Dashboard → Rate limits, with your login). The numbers are per model and per Google Cloud project. RPM: requests per minute. TPM: input tokens per minute. RPD: requests per day.

| Model | RPM | TPM | RPD | Checked on |
|---|---|---|---|---|
| `gemini-3.5-flash-lite` | | | | |
| `gemini-3.6-flash` | | | about 20 (from earlier notes) | |
| `gemini-3.8-flash` | | | | |
| `gemini-embedding-001` | | | | |

The daily limit resets at midnight Pacific time, which is 1:30 PM in India (12:30 PM during US daylight saving time).

## 3. Smoke test results

`python -m scripts.llm_smoke --model <id>` runs 8 calls.

**`gemini-3.5-flash-lite`, 8 December 2026: all must-pass cases passed.**

| # | Case | Result |
|---|---|---|
| 1 | Plain text reply | Pass |
| 2 | One tool call, automatic execution off | Pass: `get_weather(city="Ahmedabad")` |
| 3 | Two tool calls in one reply | Pass: Surat and Rajkot in the same reply |
| 4 | Tool result sent back, final text | Pass. The reply carries a thought signature, so the model's turn must be sent back unchanged inside a run |
| 5 | JSON output matching a schema | Pass |
| 6 | Tools and JSON output together | Accepted by the API. With nothing to call, the model answered in JSON |
| 7 | Cut-off reply | `finish_reason=MAX_TOKENS` and **the text is not empty** (33 characters). A cut-off must be detected from `finish_reason`, not from an empty reply (Phase 1) |
| 8 | Embedding | `gemini-embedding-001`, 3072 dimensions |

A blocked prompt was not provoked. The SDK reports it as `prompt_feedback.block_reason` with no candidates; Phase 1 treats that as a failure too.

Other models available to this key on 8 December: `gemini-3.6-flash`, `gemini-3.7-flash`, `gemini-3.8-flash`, `gemini-3.5-flash`, `gemini-3.1-flash-lite`, `gemini-embedding-2`. Run the smoke test on a model before giving it a role.

## 4. Model-call budget per gate

Estimates. "Days" assumes the agent model's daily limit once it is filled in above; with the lite model it is expected to be well above these numbers.

| Gate | What needs the real model | Calls (about) |
|---|---|---|
| Phase 0 | Smoke test, once per model tried | 8 per model |
| Phase 1 | Language evals without judge: 44 scenarios, 129 turns. With the LLM judge on the judge model: 44 more. Manual chat on the phone: about 30 | 130 + 44 + 30 |
| Phase 2 | Language evals again (130), multi-session recall set (about 60 turns plus summaries and extraction, about 100), embeddings (separate limit) | about 230 |
| Phase 3 | 30 tool scenarios with up to 3 calls each (90), language evals (130) | about 220 |
| Phase 4 | 60 time phrases (60), soak with 50 reminders (no model calls when firing) | about 60 |
| Phase 5 | 25 injection cases (each: agent and firewall, about 3 calls, 75), 30 current-fact questions (about 4 calls each, 120) | about 200 |
| Phase 6 | 20 multi-step goals (up to 40 calls each; plan on 15, 300) | about 300 |
| Phase 7 | 15 poisoned emails (about 45), live checks (about 20) | about 65 |
| Phase 8 | 40 fixture tasks at a median of 15 calls (600), 10 real sites (150) | about 750 |
| Phase 9 | 40 fixture tasks (about 700), 5 real flows (about 100) | about 800 |

Reruns reuse saved model replies when the prompt has not changed (from Phase 3), which cuts repeat runs to the changed cases only.
