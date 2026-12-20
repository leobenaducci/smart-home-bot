```python
import json, os, subprocess
from urllib.parse import urlencode

# HomeCore keeps the person's calendar as their phone last sent it, and answers
# only for the person this assistant belongs to.
USER_ID = os.environ.get("HOMECORE_USER_ID", "")
TOKEN = os.environ.get("HOMECORE_PROXY_TOKEN", "")
HOMEWEB = os.environ.get("HOMECORE_URL") or os.environ.get(
    "TASKS_API_URL", "https://hub.home:21001/tasks/api").replace("/tasks/api", "")


def _get(params):
    if not USER_ID or not TOKEN:
        return {"error": "This assistant has no person's calendar to read."}
    cmd = ["curl", "-sk", "--max-time", "20",
           "-H", f"X-Proxy-Secret: {TOKEN}", "-H", f"X-Proxy-User: {USER_ID}",
           f"{HOMEWEB}/chat/calendar/events?{urlencode(params)}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    try:
        out = json.loads(r.stdout)
    except Exception:
        return r.stdout.strip() or r.stderr.strip()
    # The milliseconds are for the widget; the model reads `start` and `end`.
    for e in out.get("events", []) if isinstance(out, dict) else []:
        e.pop("start_ms", None)
        e.pop("end_ms", None)
        e.pop("account", None)
    return out


def list_calendar_events(start="today", days=1, **kw):
    """What is on the person's calendars from `start` (today, tomorrow or
    YYYY-MM-DD) for `days` days, every account together."""
    return _get({"start": str(start), "days": int(days)})


def search_calendar(query, days=30, **kw):
    """When is an event: one word over titles, places and calendar names, in
    the next `days` days."""
    return _get({"q": str(query), "days": int(days)})
```
