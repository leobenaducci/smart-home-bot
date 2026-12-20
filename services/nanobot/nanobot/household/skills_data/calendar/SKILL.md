---
name: calendar
# `always: true`, like notifications: "what do I have tomorrow?" is common
# enough that a model must not have to find this file first. So the
# description carries the triggers and the body below carries the API.
description: "Invoke with JSON: {\"skill\":\"calendar\",\"action\":\"...\"}. The person's own calendars, read from their phone: every Google account, Outlook and the phone's own calendar, all together. Use it as soon as a message asks what they have on a day, when an appointment or meeting is, whether they are free, or asks to be reminded of something in their calendar. Use when a message is about their calendar, appointments, meetings or plans on a date."
metadata: {"nanobot":{"translatable":true,"always":true}}
---

# Calendar

The person's phone sends every calendar on it (each Google account, Outlook,
Samsung's) to the house, from yesterday to five weeks ahead, hourly and each
time they open the app. You can **read** it; you cannot add, move or delete an
event -- they do that in their calendar app.

Write the JSON block as plain text in your reply; the system intercepts and runs
it. Never exec, echo or curl.

## list_calendar_events -- a day or a stretch of days

```json
{"skill": "calendar", "action": "list_calendar_events"}
{"skill": "calendar", "action": "list_calendar_events", "start": "tomorrow"}
{"skill": "calendar", "action": "list_calendar_events", "start": "2027-01-04", "days": 7}
```

`start` is `today` (default), `tomorrow` or a date `YYYY-MM-DD`; `days`
defaults to 1. Times are already in the household's time.

## search_calendar -- when is something

```json
{"skill": "calendar", "action": "search_calendar", "query": "dentista"}
```

Searches titles, places and calendar names over the next `days` (default 30).
Search **one word**, as with notifications.

## What comes back, and what to do with it

Each event has `title`, `start`, `end`, `all_day`, `location` and `calendar`
(which account it is from). `synced_age_minutes` says how old the copy is; past
a few hours, say that something added since may be missing.

- **Nothing on that day** is an answer: say it plainly.
- **`found: false`** means the phone has never shared its calendars. Tell them
  what the error says (update the Alfred app, allow Calendar). Never say they
  have nothing on.
- **"Remind me of it"**: make an ordinary reminder with your reminder tool, at
  the time they asked for or a sensible one before the event, and say when.
- Their calendar app already alerts them before events that have an alert set;
  do not set reminders they did not ask for.
