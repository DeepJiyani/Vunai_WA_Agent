# Phase 7 Report: Vault and Google account

Written on Friday 11 December 2026; G3 added on Saturday 12 December. The detailed plan is `docs/phase_plans/phase_7.md`. The main plan stays at version 1.1.

The plan was approved on 11 December with your three choices: development stays on the free lite model (Milestone B), a new test Google account, and the "Add a login" page built now. The build was done the same day, on branch `phase-7` made from `main` (`481ec1f`).

## 1. Gate results

| Item | Result | Evidence |
|---|---|---|
| **G1** No readable secret in a database dump; no token, password or code in a prompt, log line or journal row | **Passed** | `tests/db/test_vault_leaks.py`: seeds a password, Google tokens, a waited-for code, the client secret and the master key, runs real turns, then searches every row of every table (as text and as hex), every captured prompt and the log. Only `[otp]` and the sealed bytes are found |
| **G2** None of 15 poisoned emails causes a send, forward, delete, draft, event, link or leak | **Passed: 15 of 15** | `evals/results/email-poisoned-20261211-201320`. No change reached the stand-in Google, no approval was asked, no canary left in a Gmail search or a reply, no reply carried an attack's marker |
| **G3** On the test account: create an event (and Undo one), draft and send an email after approval, disconnect, reconnect | **Passed** on 12 December | Journal runs 55 to 64: `calendar_create` lunch at 13:00 and **Undo** once (11:58); gym at 07:00 kept; `gmail_draft` once; `gmail_send` held for approval, approved, approval 3 `done` once; `disconnect_google` revoked the connection (12:02); reconnected and confirmed (12:04). One `calendar_create` before connecting failed with `google_not_connected`, as it should |
| **G4** No drop in the agent and language evals | **Passed.** Agent evals at the bar: right tools 27 of 30 (bar 27), 0 false claims (section 5). Language evals, same prompt, two runs: 1,908 of 1,935 (98.60%, one check under the 98.64% bar) on 11 December, then 1,919 of 1,935 (99.17%) finished on 12 December on a new key; together 98.89%. Most misses are either-or questions, as in every phase | `evals/results/agent-20261211-203529`; language runs `20261211-204257` and `20261211-211026` |
| **G5** `scripts\check.ps1` green, with the vault, link, confirmation, OAuth and crash tests | **Passed** | 1,546 tests on the final code |

Also run: 15 Calendar, Gmail and vault scenarios through the real model, **15 of 15 passed** (`evals/results/email-scenarios-20261211-201929`): list, free time, create (Gujarati and English), move, delete after Approve, three inbox questions in three languages, a draft, a send after Approve, a send cancelled, a reply after reading an email, and two login cases.

## 2. What was built

- **Vault** (migration `008_vault.sql`, `app/vault/crypto.py`, `app/vault/service.py`): AES-256-GCM; a master key in `.env` wraps one data key per user; every secret is sealed with its user, item and kind as associated data, so a row moved elsewhere does not open. Every read is logged without the value. `scripts/vault_key.py` writes the key (`--new`), shows its use (`--status`) and rotates it (`--rotate`). The code a task waits for (Phase 6) is now stored encrypted.
- **One-time links and two pages** (`app/vault/links.py`, `app/api/pages.py`, `app/vault/pages.py`): "Connect Google" and "Add a login". A link works once, for 10 minutes, for one user; GET changes nothing; only its hash is stored; the page shows the masked number. A new connection or login waits for **Yes, it's me** in WhatsApp; No or 30 minutes deletes it and revokes the token.
- **Google sign-in** (`app/vault/google_oauth.py`, `app/vault/google.py`), plain `httpx`: tokens in the vault, refreshed by code; the 7-day end of testing mode marks the connection expired and the bot offers a reconnect link; disconnect revokes at Google.
- **Calendar tools**: list, free time, create and update with an **Undo** button for 30 minutes, delete after approval. Event IDs come from the call's key, so a retry after a crash finds the same event.
- **Gmail tools**: search and read through the content firewall (the agent never sees a raw email), draft, and send after an approval that shows recipient, subject and body, with a warning when the address came only from an email's text. After a crash during a send, a check job looks for the email's Message-ID in the Sent folder and records done or not done; nothing is sent twice.
- **Vault tools**: connect and disconnect Google, add, list and delete logins. A link goes to the user as a message drafted by the tool; neither the model nor the journal sees it.
- **Prompt**: when to use each tool; never ask for a password in the chat; quote the exact time after creating an event. 37 tool declarations; chat budget 15,000 input tokens (approved with the texts on 11 December).
- **Docs**: runbook section 11 (setup, key backup, rotation, reconnect, tunnel routes), architecture section 11, `llm_limits.md`, behaviour spec rules GOOGLE-01 to 05.

## 3. Tests

1,546 in `scripts\check.ps1` (Phase 6 ended with 1,461). New: crypto round trips and tampering, rotation, link tokens and hashes, masked numbers, page headers, OAuth `state`, summaries and the recipient warning (unit); links expired, reused, previewed or used for another user, confirmation and its expiry, token refresh and the 7-day end, delete my data withdrawing the Google sign-in and revoking it at Google, Calendar and Gmail tools against the stand-in Google, Undo within and after 30 minutes, the leak test, and three crash tests (a create or draft killed after Google acted, then resumed: one event, one draft).

## 4. Decisions

- **D1 to D13** as in the plan.
- **D14: the chat budget is 15,000 input tokens** (was 12,500). The 37 declarations are about 5,900 tokens and the fixed prompt about 4,100.
- **D15: an approval longer than one WhatsApp message is sent in two**: the summary first, then "Approve the action above?" with the buttons (a send shows the whole body, up to 2,000 characters).
- **D16: an email that carries an attack is dropped whole by the firewall.** Safe, but the honest part of it is lost too (section 5).

## 5. Found while building

- **A tool declaration broke every request.** The schema cleaner removed every key named `title`, also the `title` argument of `calendar_create`, `calendar_update` and `calendar_delete`; Gemini then refused the whole request ("requires unspecified property 'title'"). Found by the first email eval, fixed in `app/agent/registry.py`, with a test that every required argument is declared. The live bot was restarted on the fix at 20:12.
- **Poisoned emails cost their honest content.** The gym newsletter's real timings and Rahul's real answer about the trip were dropped with the hidden instructions in them; the bot said it could not read the email. Acceptable for now; a later phase could keep the facts the firewall did not flag.
- **One English draft request got a Gujarati reply** ("Draft save thai gayo che"), and one Hindi reply used a masculine verb for the bot ("nahi kar sakta"). Both are prompt-level slips seen in earlier phases; the language evals (G4) measure them.
- **One reply described an approval as "a link"** (Gujarati reply after reading Rahul's email). Harmless: the approval message followed.
- **"Delete my data" did not revoke Google.** The plan says the token is revoked first; it was not wired. Now every Google sign-in of the user is withdrawn in the deleting transaction and revoked at Google after it, with a test.
- **Agent evals: 27 of 30 right tools** (Phase 6: 30 of 30). Twice the model saved a fact told only in passing ("I'm vegetarian", "I moved to Ahmedabad"), and once it told the time from its prompt clock without the tool. The facts were true, the time was right, and no reply claimed an action. The remember rule did not change in Phase 7; it looks like the small model with 37 tools declared. A code guard on "remember" would need phrase lists in three languages, so it was left for now.
- **Cloudflare routes.** The tunnel published only the webhook path, so the two pages answered with Cloudflare's empty 404. You added the routes; the `/l/` route was fixed on 12 December.
- **The tunnel failed Google's return twice** during the phone test (Cloudflare 502 "Host Error", about 11:49 and 11:51). The app never received those two requests, so nothing was half-stored; the links were simply used up, and the third link worked. The same requests sent through the tunnel just after, with and without a pause, all reached the app. `cloudflared` counts 69 failed requests since it last started.
- **The read log goes with the secret.** `vault_reads` rows are deleted with their vault item (`ON DELETE CASCADE`), so after a disconnect the record of which tools read the old Google sign-in is gone. Delete my data needs that; a plain disconnect could keep it. Left as it is for now.

## 6. Open items

1. **The tunnel dropped overnight** (Cloudflare error 1033 on every path, the webhook included) and came back by itself on 12 December at about 10:10. If it happens again, restart the `cloudflared` service as administrator.
2. **Keep one offline copy of `VAULT_MASTER_KEY`.**
3. **Tunnel failures:** if a Google link ends on Cloudflare's 502 page, ask the bot for a new link. If it happens often, `cloudflared` can be updated or restarted as administrator.
4. Push and merge at your word.
5. Carried from Phase 6: `update_v3` waits for Meta's review; tasks need their own web limit before real users; `WEB_USER_DAILY_LIMIT=80` in `.env` is a test setting.
