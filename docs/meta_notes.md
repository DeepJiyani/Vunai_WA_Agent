# Meta and WhatsApp notes

Facts about Meta's platform that shape our code. Each note says where it came from and when it was checked.

## 1. How webhooks identify a user (for the Phase 1 schema)

Checked 8 December 2026. **Source: third-party guides; Meta's own page was not found in the search.** Recheck against Meta's developer documentation and a real webhook before writing the Phase 1 migration.

- WhatsApp is adding **usernames**. A user who sets one can talk to a business without sharing their phone number.
- So webhooks now carry a **business-scoped user ID (BSUID)** in a `user_id` field. It is reported in message webhooks since about April 2026. There is also `parent_user_id` (shared across linked business portfolios), and `recipient_user_id` on status updates.
- The same person has a **different BSUID for each business portfolio**. A user who changes their phone number gets a new BSUID, and Meta sends a system message about it.
- For a user with a username, `from` and `wa_id` **may be missing** from the payload. Code must not assume a phone number is always there.
- Sending by BSUID, without a phone number, is reported to arrive in the second half of 2026; the exact field name and date need checking.

**What this means for us**

| Where | Decision |
|---|---|
| `users` table (Phase 1) | Our own ID as primary key. Phone number and Meta `user_id` (BSUID) as two separate, nullable, unique columns, as the main plan says. Match an incoming message by BSUID first, then phone number, and fill in whichever is missing |
| Webhook schema (Phase 1) | `from`, `wa_id` and `recipient_id` become optional; `user_id`, `parent_user_id` and `recipient_user_id` are added. Today a message without `from` fails validation and is ignored (answered 200 and logged), so nothing crashes, but the message would be lost |
| Access check (Phase 1) | Invitations (`scripts/add_user.py`) are by phone number. A username-only user cannot be matched until they have written once with a phone number present; handle as "unknown number" |
| Sending | By phone number for now; revisit when sending by BSUID is confirmed |

**First thing to do when the tunnel works:** save one real incoming webhook body (with the message text removed) to `tests/fixtures/` and check which of these fields Meta actually sends to us.

Sources:
- [Twilio changelog: WhatsApp usernames and BSUID](https://www.twilio.com/en-us/changelog/whatsapp-usernames--new-business-scoped-user-id--bsuid--field-re)
- [Alibaba Cloud: WhatsApp BSUID integration guide](https://www.alibabacloud.com/help/en/chatapp/use-cases/whatsapp-bsuid-integration-guide-tutorial)
- [Kapso: WhatsApp BSUIDs and usernames, what developers need to change in 2026](https://kapso.com/blog/whatsapp-bsuid-usernames-2026)
- [Medium: Meta BSUID is live in WhatsApp Cloud API](https://medium.com/@matthias_20536/meta-bsuid-is-live-in-whatsapp-cloud-api-what-to-change-in-your-webhooks-and-crm-9b6dc69058dd)

## 2. Our WhatsApp account (checked 8 December 2026 through the Graph API)

| Item | State |
|---|---|
| Number | +91 90234 72344, verified name "vunai", Cloud API, account mode LIVE, status CONNECTED |
| Token in `.env` | System-user token, never expires, app `WA_AGENT`, scopes `whatsapp_business_messaging`, `whatsapp_business_management`, `business_management` |
| App webhook | `https://chat.vunarc.com/api/v1/whatsapp/webhook`, `messages` field subscribed |
| WhatsApp Business Account → app subscription | Added on 8 December 2026 with `POST /<WABA_ID>/subscribed_apps` (it was empty before, so Meta sent no message events). Undo: `DELETE` on the same address |
| Payment method | Not checked yet (needed for templates outside the 24-hour window) |

## 3. Templates

Submitted on 8 December 2026 through the Graph API (`POST /<WABA_ID>/message_templates`), category Utility. Status right after submission: PENDING (Meta review). Check with `GET /<WABA_ID>/message_templates?fields=name,language,status,category`.

| Template | Language | Body | Button |
|---|---|---|---|
| `reminder_v1` | `en` | Reminder: {{1}}<br><br>You asked me to remind you about this. | none |
| `reminder_v1` | `gu` | રિમાઇન્ડર: {{1}}<br><br>તમે મને આ યાદ કરાવવા કહ્યું હતું. | none |
| `reminder_v1` | `hi` | रिमाइंडर: {{1}}<br><br>आपने मुझे यह याद दिलाने को कहा था। | none |
| `update_v1` | `en` | You have an update on your request. Tap Show to see it. | Quick reply "Show" |
| `update_v1` | `gu` | તમારી વિનંતી અંગે નવી માહિતી છે. જોવા માટે બતાવો દબાવો. | Quick reply "બતાવો" |
| `update_v1` | `hi` | आपके अनुरोध के बारे में नई जानकारी है। देखने के लिए दिखाएं दबाएं। | Quick reply "दिखाएं" |

Rules that matter when sending them (Phase 4):
- `{{1}}` in `reminder_v1` is the reminder text. A template variable may not contain new lines, tabs or more than four spaces in a row, so code must flatten the text before sending, and keep it short.
- The quick-reply button's payload is set at send time; Phase 4 puts the held message's ID in it so the tap can be routed by code.
- Approval status, checked 8 December 2026: all six versions **APPROVED**. `reminder_v1` stayed Utility; **Meta re-classed `update_v1` (all three languages) as Marketing**. Marketing messages cost more and Meta may limit how many reach one person; Phase 4 decides whether to keep it or submit a new utility wording.
- Sending a template outside the 24-hour window needs a payment method on the account (not added yet; needed from Phase 4).
