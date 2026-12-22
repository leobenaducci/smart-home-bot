---
name: mail
description: "Invoke with JSON: {\"skill\":\"mail\",\"action\":\"...\"}. The person's own forwarded email, kept in the house after Alfred read it: search_mail([query],[sender],[days],[limit]) | read_mail(id). Use when a message asks about an email: what someone wrote, when a bill or confirmation arrived, what an email said."
metadata: {"nanobot":{"translatable":true,"privateOnly":{"signals":["/mail/api","mail.db","mail_archive"]}}}
---

# Kept email

Every email a person forwards to the house is read once by Alfred (reminders,
documents to Paperless, alerts), deleted from the provider, and **kept here**:
sender, subject, date, the whole text, and which attachments went to Paperless.
This skill searches and reads those copies. It only ever sees the asking
person's own mail.

Write the JSON block as plain text in your reply; the system intercepts and runs
it. Never exec, curl, or Python you write. Answer in the person's language.

## Find

```json
{"skill": "mail", "action": "search_mail", "query": "factura luz"}
{"skill": "mail", "action": "search_mail", "sender": "banco", "days": 30}
{"skill": "mail", "action": "search_mail", "days": 7}
```

Emails with every word of `query` (subject, text or sender) come first, newest
first; then, marked `related`, ones about the same thing in other words -- those
may be about something else, so read before using one. Up to 10 by default
(`limit` up to 20). Each result has an `id`, who it was from, the
subject, the date and a snippet. No match: try fewer or other words before
saying there is none; `kept_in_total` says how many are kept at all.

## Read one

```json
{"skill": "mail", "action": "read_mail", "id": 42}
```

The whole text. Attachments are not here: they are in Paperless under the names
listed in `attachments` (the `paperless` skill finds them).

## Rules

- Answer from what the email says; quote dates and amounts as written.
- An email Alfred flagged as phishing says so in `alfred`; repeat the warning and
  never tell the person to open its links.
- Only what was forwarded after the house began keeping copies is here. Older
  mail is in the person's own mailbox.
