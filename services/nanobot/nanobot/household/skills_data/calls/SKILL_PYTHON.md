```python
import subprocess, json, os

# HomeCore, the same host and credentials as the chores skill.
BASE = os.environ.get("TASKS_API_URL", "").replace("/tasks/api", "/chat/calls")
USER_ID = os.environ.get("HOMECORE_USER_ID", "")
TOKEN = os.environ.get("HOMECORE_PROXY_TOKEN", "")

def _curl(path, params=None, max_time=15):
    if not BASE or not USER_ID or not TOKEN:
        return {"error": "This assistant has no access to phone calls (TASKS_API_URL/HOMECORE_USER_ID/HOMECORE_PROXY_TOKEN missing)."}
    # What is asked goes in the body, on stdin: addresses and command lines end up in logs.
    body = json.dumps({k: v for k, v in (params or {}).items() if v not in (None, "")})
    url = f"{BASE}/{path}"
    cmd = ["curl", "-sk", "--max-time", str(max_time), "-X", "POST",
           "-H", "Content-Type: application/json", "--data-binary", "@-",
           "-H", f"X-Proxy-Secret: {TOKEN}", "-H", f"X-Proxy-User: {USER_ID}", url]
    r = subprocess.run(cmd, input=body, capture_output=True, text=True, timeout=max_time + 5)
    try:
        return json.loads(r.stdout)
    except Exception:
        pass
    if r.returncode == 28:
        return {"error": f"HomeCore did not answer within {max_time}s. Nothing is known; say so."}
    return {"error": (r.stdout.strip() or r.stderr.strip() or f"HomeCore could not be reached (curl exit {r.returncode}).")[:300]}

def list_calls(person=None, days=None, limit=None):
    return _curl("list", {"person": person, "days": days, "limit": limit})

def search_calls(query, person=None):
    return _curl("search", {"q": query, "person": person})

def read_call(id, part=1):
    return _curl(f"read/{int(id)}", {"part": part})
```

Call the function matching the `action` field. Print the result with `print(json.dumps(result, indent=2, ensure_ascii=False))`.
