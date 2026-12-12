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
| Embeddings | `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS` | `gemini-embedding-001`, 768 dimensions | Phase 2 |

## 2. Free-tier limits

From AI Studio (Dashboard → Rate limits), read on 8 December 2026. The numbers are per model and per Google Cloud project, so every model has its own daily allowance. RPM: requests per minute. TPM: input tokens per minute. RPD: requests per day.

| Model | RPM | TPM | RPD | Use |
|---|---|---|---|---|
| `gemini-3.5-flash-lite` | 15 | 250K | 500 | All four roles today |
| `gemini-3.1-flash-lite` | 15 | 250K | 500 | Spare daily allowance (not smoke-tested yet) |
| `gemini-3.6-flash` | 5 | 250K | 20 | Too few calls for daily work |
| `gemini-3.8-flash` | 5 | 250K | 20 | Too few calls for daily work |
| `gemini-4-hydrogen` | 5 | 250K | 20 | LLM judge for the language evals |
| `gemini-embedding-001` | 100 | 30K | 1,000 | Memory embeddings (Phase 2) |

What this means:
- **The agent has 500 calls a day.** A chat reply takes 1 call until Phase 3, then 1 to 3. Development chats, evals and gate runs all share these 500 calls, so a full eval run (about 130 calls) uses a quarter of a day.
- **15 calls a minute is the tighter limit** when several things run together. The shared rate limiter in Phase 1 keeps the chat, task, browser and eval traffic inside it, with chat first.
- **A second 500-call allowance:** `gemini-3.1-flash-lite` has its own limits. After its smoke test it can take `UTILITY_MODEL` (summaries and fact extraction, Phase 2) so they don't use the agent's calls. This is a config change only.
- **The judge allows 20 calls a day**, so the 44 judged scenarios of a full eval run need 3 days, or a judge on a model with more calls.
- On 8 December the usage column already showed 317 of 500 flash-lite calls and more than 20 calls on the 20-a-day models, from development and eval runs. Keep an eye on this column; if usage appears that nobody ran, the key is in use somewhere else (for example an old deployment) and should be replaced.

The daily limit resets at midnight Pacific time, which is 1:30 PM in India (12:30 PM during US daylight saving time).

**Calls per purpose (Phase 2).** Every call goes through the shared limiter with a purpose. The limiter keeps the per-minute limit, and purposes other than chat leave calls a minute free for it.

**The daily limit is Gemini's to say (decided 9 December 2026).** The limiter does not count the day's calls. Every call goes to Gemini, and the bot sends its "today's limit" message, or a close or an eval run waits for the reset, only when Gemini refuses with its daily-limit error. So a new key from another Google Cloud project works at once. The cost: nothing reserves part of the day for chat, so a long eval run can use up the day's calls before the users do.

| Purpose | What | Calls a minute left for chat |
|---|---|---|
| `chat` | A reply | |
| `memory` | Fold of a long session (1 call), close of a session (2 calls: summary and facts) | 2 |
| `embed` | Facts after a close (1 call for all of them), a message when the facts no longer all fit, housekeeping | (its own model) |
| `eval` | Language, memory and agent evals | 2 |

A normal session costs its replies plus 2 utility calls and 1 embedding when it closes. A user with few facts needs no embedding call per message: all their facts fit in the prompt.

**Calls of a reply (Phase 3).** Plain chat is still one call. A reply that uses a tool takes one more call per round of tools: "remember this" or "what time is it" is 2 calls, "forget that" usually 3 (find the fact, delete it, reply). A run never takes more than 8 calls (the eighth without tools); a reply whose numbers came from nowhere is written again once, which counts among the 8. Every call declares the six tools: 718 input tokens as Gemini counts them (9 December 2026), so the chat budget went from 6,000 to 8,000 input tokens.

**Phase 4.** Eleven tools are declared on every call (the five reminder tools added): 1,829 input tokens, and the fixed prompt is 3,089 (measured with Gemini's counter on 10 December 2026, after the last changes at the gate). To keep about the same room for recent messages, the chat budget went from 8,000 to 9,500 input tokens (decision D16 in the Phase 4 plan). "Remind me tomorrow at 8" is 2 calls. A reminder firing, a button press and the missed or stopped notices are code: no model call.

**Phase 5.** Thirteen tools are declared on every call (`web_search` and `fetch_page` added): 2,253 input tokens, and the fixed prompt is 3,342 (measured on 10 December 2026). The chat budget went from 9,500 to 10,500 input tokens, and tool results got 1,300 (room for two web results). Every web call adds one call to `FIREWALL_MODEL` (purpose `firewall`), so a question answered from one search is 3 calls: the agent, the firewall, the agent again. A user may cause at most 20 web calls a day (`WEB_USER_DAILY_LIMIT`), and the month at most 900 Tavily searches (`SEARCH_MONTHLY_LIMIT`).

**Phase 6.** Twenty-three tools are declared on every call (the ten task tools added): 3,938 input tokens, and the fixed prompt is 3,719 (measured with Gemini's counter on 11 December 2026). To keep about 1,750 tokens for recent messages the chat budget went from 10,500 to 12,750 input tokens (decision D11 in the Phase 6 plan). A task's runs carry its ID and count against its own budget of 40 model calls; a follow-up wakes it at most every 15 minutes. Approvals, button answers, STOP ALL and the update notice are code: no model call. The firewall now runs on `gemini-3.1-flash-lite`, which has its own 500 calls a day, and falls back to `gemini-3.5-flash-lite` when it is overloaded; a reply makes at most 3 web calls.

**Phase 7.** Thirty-seven tools are declared on every call (five Calendar, four Gmail and five vault tools added): about 5,900 input tokens, and the fixed prompt is about 4,100 (measured with Gemini's counter on 11 December 2026). The chat budget went from 12,500 to 15,000 input tokens to keep room for recent messages. A Gmail search or read is one firewall call besides the agent's, as a web page is; Calendar calls, links, confirmations, Undo and the Sent-folder check after a crash are code: no model call.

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

**`gemini-3.1-flash-lite`, 9 December 2026: all must-pass cases passed.** On 8 December its first runs failed on "503 high demand" (15 of 21 calls), not on the model's behaviour. It is the spare allowance for `UTILITY_MODEL`, a config change only; Phase 2 keeps `gemini-3.5-flash-lite` for all roles.

A blocked prompt was not provoked. The SDK reports it as `prompt_feedback.block_reason` with no candidates; Phase 1 treats that as a failure too.

Other models available to this key on 8 December: `gemini-3.6-flash`, `gemini-3.7-flash`, `gemini-3.8-flash`, `gemini-3.5-flash`, `gemini-3.1-flash-lite`, `gemini-embedding-2`. Run the smoke test on a model before giving it a role.

## 4. Model-call budget per gate

Estimates, against the agent model's 500 calls a day (less whatever development uses that day). Anything above about 400 calls is spread over two or more days.

| Gate | What needs the real model | Calls (about) |
|---|---|---|
| Phase 0 | Smoke test, once per model tried | 8 per model |
| Phase 1 | Language evals without judge: 44 scenarios, 129 turns. With the LLM judge on the judge model: 44 more. Manual chat on the phone: about 30 | 130 + 44 + 30 |
| Phase 2 | Language evals again (130), memory evals (10 scenarios: 35 replies and 12 session closes of 2 calls, about 60; 12 embeddings on their own limit), live checks on the phone (about 40) | about 230 |
| Phase 3 | 30 tool scenarios with up to 3 calls each (90), language evals (130) | about 220 |
| Phase 4 | 60 time phrases (about 2 calls each, 120), agent evals (90), language evals (130), phone (about 20); the soak uses the fake model | about 360, 1 or 2 days |
| Phase 5 | 25 injection cases (each: agent and firewall, about 3 calls, 75), 30 current-fact questions (about 4 calls each, 120), agent evals (90), language evals (130), phone (about 30) | about 450, 1 or 2 days |
| Phase 6 | 20 multi-step goals (up to 40 calls each; plan on 15, 300) | about 300 |
| Phase 7 | 15 poisoned emails (about 4 calls each, 60), 15 Calendar, Gmail and vault scenarios (about 60), agent evals (90), language evals (130), phone (about 40) | about 380, 1 or 2 days |
| Phase 8 | 40 fixture tasks at a median of 15 calls (600), 10 real sites (150) | about 750, 2 days or more |
| Phase 9 | 40 fixture tasks (about 700), 5 real flows (about 100) | about 800, 2 days or more |

Reruns can reuse saved model replies (`--cache` on `scripts.run_evals` and `scripts.run_agent_evals`, from Phase 3): a request seen before, with the same prompt, messages, tools and settings, is answered from `evals/cache` without a call. Gate runs of changed code run without it.

**Phase 3, measured on 9 December 2026:** an agent eval scenario took 2 to 4 calls; the six-scenario test runs during the prompt tuning used about 100 calls in all. The language evals now go through the agent loop with the tools declared; a conversation that uses no tool costs what it did before.
