```python
import subprocess, json, os
from urllib.parse import urlencode

# HomeCore, the same host and credentials as the chores skill.
BASE = os.environ.get("TASKS_API_URL", "").replace("/tasks/api", "/mail/api")
USER_ID = os.environ.get("HOMECORE_USER_ID", "")
TOKEN = os.environ.get("HOMECORE_PROXY_TOKEN", "")

def _curl(path, params=None, max_time=15):
    if not BASE or not USER_ID or not TOKEN:
        return {"error": "This assistant has no access to kept email (TASKS_API_URL/HOMECORE_USER_ID/HOMECORE_PROXY_TOKEN missing)."}
    url = f"{BASE}/{path}"
    if params:
        url += "?" + urlencode({k: v for k, v in params.items() if v not in (None, "")})
    cmd = ["curl", "-sk", "--max-time", str(max_time),
           "-H", f"X-Proxy-Secret: {TOKEN}", "-H", f"X-Proxy-User: {USER_ID}", url]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=max_time + 5)
    try:
        return json.loads(r.stdout)
    except Exception:
        pass
    if r.returncode == 28:
        return {"error": f"HomeCore did not answer within {max_time}s. Nothing is known; say so."}
    return {"error": (r.stdout.strip() or r.stderr.strip() or f"HomeCore could not be reached (curl exit {r.returncode}).")[:300]}

def search_mail(query=None, sender=None, days=None, limit=None):
    return _curl("search", {"q": query, "from": sender, "days": days, "limit": limit})

def read_mail(id):
    return _curl(f"message/{int(id)}")
```

Call the function matching the `action` field. Print the result with `print(json.dumps(result, indent=2, ensure_ascii=False))`.
