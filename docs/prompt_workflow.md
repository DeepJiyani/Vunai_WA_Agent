# Prompt Workflow: Claude, GPT and Gemini

This is how the conversation prompts are organised, tried out and improved. The goal is that every
model detects the user's language and script (Gujarati, Hindi, English, romanized, mixed) and
replies naturally in that same language and script.

The rules themselves live in **[bot_behaviour_spec.md](bot_behaviour_spec.md)**. Every prompt
implements them, and every eval check cites a rule ID.

## Where things live

```
docs/bot_behaviour_spec.md        rules with IDs (source of truth, never loaded at runtime)
app/bot/prompts/
  _persona.md                     shared persona, injected via {persona}
  claude/  openai/  gemini/       one self-contained folder per provider
    system.md                     the fixed prompt, written in that model's best style
    turn.md                       per-turn block ({now}, {turn_hint}), sent after system.md
    examples.md                   few-shot examples, injected via {examples}
    settings.toml                 model, max_tokens, temperature, reasoning_effort
app/bot/language.py               script detector → per-turn language hint
app/bot/prompt_loader.py          loads, validates and renders a prompt; computes prompt_version
app/bot/chat_session.py           in-memory multi-turn chat with one provider
evals/conversations/*.yaml        scripted test conversations (user turns only)
evals/checks.py                   automatic rule checks
evals/judge.py                    optional LLM judge
scripts/chat_cli.py               interactive terminal chat
scripts/run_evals.py              runs the evals and writes a report
```

Each `system.md` must contain `{persona}` and `{examples}`, and each `turn.md` must contain
`{now}` and `{turn_hint}`. The loader refuses a prompt with a missing or misplaced placeholder.

Keep `system.md` identical on every turn: put nothing there that changes per turn or per user.
Providers then serve it from their prompt cache, so the ~3,500–5,000 token prompt is billed at a
fraction of the price after the first message (Claude: about 5% of the input price, marked
explicitly in the client; OpenAI and Gemini cache matching prefixes automatically). Check
`cache_read_tokens` in Claude's usage to confirm it's working.

`{turn_hint}` is built in code each turn ([app/bot/turn_hint.py](../app/bot/turn_hint.py)): the
script to reply in, and a note when the bot's previous reply already asked a question. Small
models follow these per-turn facts more reliably than general rules.

`prompt_version` is a short hash of the static inputs (template, examples, persona and settings).
It changes whenever you edit a prompt, and stays the same across turns and users, so every
report shows exactly which prompt produced it.

## Try a prompt by hand

```powershell
uv run python -m scripts.chat_cli                                  # Gemini (default)
uv run python -m scripts.chat_cli --model gemini-3.6-flash         # try another Gemini model
uv run python -m scripts.chat_cli --provider claude                # needs ANTHROPIC_API_KEY
uv run python -m scripts.chat_cli --provider openai                # needs OPENAI_API_KEY
```

Status: Gemini (`gemini-3.5-flash-lite`) was tuned on 2026-11-30 and Claude
(`claude-haiku-5-5`, medium effort) on 2026-12-02, when failed checks over 115 replies fell from
42 to 13. The same prompt on `claude-sonnet-5-5` had no failures on 18 of the harder turns, so
Sonnet is now the Claude default. The OpenAI prompt has the same lessons but has not been run
yet (no key).

Inside the chat:

| Command | What it does |
| --- | --- |
| `/new` | Start a new chat; also re-reads the prompt files, so edits apply at once |
| `/model NAME` | Switch model (starts a new chat) |
| `/provider NAME` | Switch provider: claude, openai, gemini (starts a new chat) |
| `/system` | Show the exact system prompt for the next turn |
| `/save` | Save the chat to `evals/results/chats/` as a UTF-8 file |
| `/quit` | Exit |

If Gujarati or Hindi looks broken in the terminal, `/save` the chat and open the file in
VS Code. Only the selected provider's API key is needed.

## Run the evals

```powershell
uv run python -m scripts.run_evals                                 # Gemini, all scenarios
uv run python -m scripts.run_evals --tag gujarati short            # filter by tag
uv run python -m scripts.run_evals --scenario gujlish-exam hinglish-mood-off
uv run python -m scripts.run_evals --judge gemini --judge-model gemini-4-hydrogen
uv run python -m scripts.run_evals --providers claude openai       # once those keys exist
```

Each run writes `evals/results/<timestamp>/` (gitignored), containing:

- `report.md`: summary, failures by rule, judge scores, every conversation, and a
  **native-speaker review sheet**.
- `results.json`: the same data for tooling.

**Judge.** A judge never scores runs from its own model. A different model from the same
provider is allowed (for now, `gemini-4-hydrogen` judges `gemini-3.6-flash`), and the report
flags it, because same-family models share style biases. Native review decides.

**Free-tier limits.** The Gemini key uses the free API tier. A Google AI Pro subscription
covers the Gemini app, not API quota. Calls are paced with `--rpm` (default 10), temporary errors
are retried, and results are saved after every conversation. If the daily quota runs out, the run
stops cleanly; continue later with `--resume evals/results/<timestamp>`. A full run is about
115 reply calls and takes about 12 minutes.

**Gemini models on this key (observed 2026-11-30):**

| Model | Status |
| --- | --- |
| `gemini-3.5-flash-lite` | **Bot default.** About 2 s per reply, enough daily quota for full runs |
| `gemini-3.6-flash` | Higher tier, but only 20 requests/day and 5/minute on the free tier |
| `gemini-4-hydrogen` | Available, often overloaded (503); possible judge for small runs |
| `gemini-3.8-flash` | Often overloaded (503) |
| `gemini-4-argon`, `-carbon`, `-neon` | No free quota (429) |
| `gemini-2.5-*` | Retired for new users (404) |

## Writing a scenario

```yaml
- id: gujlish-exam                       # unique
  title: Romanized Gujarati, exam tomorrow
  tags: [gujarati, romanized, time]
  now: "2026-11-28T21:00:00+05:30"       # optional fixed clock (default: Saturday 7:30 PM IST)
  max_chars: 450                         # optional length cap
  turns:
    - user: "kal maths nu paper che"
      note: "kal = tomorrow here"        # shown to reviewers
    - user: "ok"                         # short: inherits the previous expected script
    - user: "hi"
      expect: latin                      # override: gujarati | devanagari | latin | any
```

By default, a reply is expected in the **same script as the user's message**. Short messages
("ok", "hmm", emoji) inherit the previous expectation, which tests rule LANG-05.

## Refinement loop

1. Run a baseline: `run_evals` (add `--judge` when quota allows).
2. Group the failures by rule and provider (see "Failures by rule" in the report).
3. Edit **only that provider's** `system.md` or `examples.md`, and note the change and the reason
   in your commit message.
4. Re-run the failing scenarios, then the full suite, and compare with the baseline using the
   `prompt_version` column.
5. Repeat until the provider meets the exit criteria.

To change a rule for everyone, update the spec first, then all three prompts.

**Exit criteria, per provider:**

- 100% script match, including romanized replies staying romanized and no switch after short replies.
- 0 robotic phrases, sycophantic openers or reasoning leaks.
- At most 1 question in at least 95% of turns.
- Judge average of at least 4/5 on naturalness and language.
- Approval from native Gujarati and Hindi speakers using the review sheet. This is the deciding gate.

## Provider notes

- **Claude** (`claude-sonnet-5-5`): no temperature; thinking depth is set with `reasoning_effort`.
  The server-side refusal fallback is enabled, so a safety decline (for example on a crisis
  message) is answered by a fallback model instead of returning nothing.
- **OpenAI** (`gpt-4o-mini`): temperature applies. `reasoning_effort` is used only with
  reasoning models (o-series, gpt-5*), where temperature is skipped automatically.
- **Gemini** (`gemini-3.5-flash-lite`): `reasoning_effort` maps to a thinking level (Gemini 3+) or a
  thinking budget (Gemini 2.x). Gemini is the current focus; see the model table above.
