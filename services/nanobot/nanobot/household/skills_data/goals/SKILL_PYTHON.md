# Python Translation Guide

```python
import subprocess, json, os

# Same HomeCore host and per-user credentials as the other skills.
BASE = os.environ.get("TASKS_API_URL", "https://hub.home:21001/tasks/api").replace("/tasks/api", "/chat/api")
USER_ID = os.environ.get("HOMECORE_USER_ID", "")
TOKEN = os.environ.get("HOMECORE_PROXY_TOKEN", "")


def _ask(action, **what):
    if not USER_ID or not TOKEN:
        return {"error": "This account has no goals (HOMECORE_USER_ID/HOMECORE_PROXY_TOKEN missing)."}
    body = {**what, "action": action, "origin": os.environ.get("NANOBOT_SESSION_KEY", "")}
    r = subprocess.run(["curl", "-sk", "--max-time", "50", "-X", "POST", "-H", f"X-Proxy-Secret: {TOKEN}",
                        "-H", f"X-Proxy-User: {USER_ID}", "-H", "Content-Type: application/json",
                        "-d", json.dumps(body), f"{BASE}/goals"], capture_output=True, text=True, timeout=55)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"error": r.stdout.strip()[:300] or r.stderr.strip()[:300] or "no answer"}


def create(title, tasks, why="", **_):
    return _ask("create", title=title, why=why, tasks=tasks)


def start(goal=None, **_):
    return _ask("start", goal=goal)


def pause(goal=None, **_):
    return _ask("pause", goal=goal)


def drop(goal=None, **_):
    return _ask("drop", goal=goal)


def list(**_):
    return _ask("list")


def show(goal=None, **_):
    return _ask("show", goal=goal)


def add(task, goal=None, **_):
    return _ask("add", goal=goal, task=task)


def answer(task, text, goal=None, **_):
    return _ask("answer", goal=goal, task=task, text=text)


def done(task, goal=None, **_):
    return _ask("done", goal=goal, task=task)
```

`create(title, tasks, why)`, `start(goal)`, `pause(goal)`, `drop(goal)`, `list()`, `show(goal)`, `add(task, goal)`,
`answer(task, text, goal)`, `done(task, goal)`. `goal` is a title, part of one, or a number.
