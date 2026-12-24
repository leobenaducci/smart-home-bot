"""The nightly review: what went wrong yesterday, and what was slower than it
should have been, written up as issues a person can hand to the Programmer.

    improve review                 yesterday, on the Programmer's local model
    improve review --day D         another day
    improve review --no-model      the numbers and the worst turns, no write-up
    improve review --dry-run       print the report, file nothing

Code picks the evidence; the model only reads it. `collect.signals_of` decides
which turns are worth a look -- a 👎, a Stop, a correction, a failed or looping
turn, and since 2026-11-30 an `action` that took longer than an action should
or called too many tools -- so a turn that "worked, just slowly" is found even
though nobody complains about it. The model is given those episodes, already
redacted (the inbox), plus a day of counts, and asked for a short list of
issues: what happened, the likely cause, where a fix would go.

Why the Programmer's local model and not anything else: it runs here, so the
house's turns never leave it, and it is not Go -- Go serves a person at the
keyboard (CLAUDE.md), and this runs at 2am with nobody there. Asking it is
what reserves the Studio's card: the socket at :11460 starts the model and
reserves the card, and the model stops itself when idle. If the card is
taken, the call times out and the review still goes out, code only.

Nothing here fixes anything. Each issue is evidence for a fix request with a
button to the Programmer (nightly.py: one request per cause, shown once it has
been seen on enough nights); a person presses it or does not.
"""
from __future__ import annotations

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

import measure as M
import nightly as N

# What one issue may say. The model is asked for these keys and anything else
# is dropped, so a chatty answer cannot grow the report.
ISSUE_KEYS = ("title", "episodes", "what_happened", "likely_cause", "where", "fix_idea", "subject", "severity")
SEVERITIES = ("high", "medium", "low")
MAX_ISSUES = 6
# Episodes the model sees. Worst first; a day with more than this has a
# pattern, and twenty examples of it show the pattern as well as forty.
MAX_EPISODES = 20
TEXT_CLIP = 400
# A cold start reserves the card (it may wait for the Studio's shot to end)
# and loads ~10 GB; the write-up itself is a minute or two.
MODEL_TIMEOUT_S = 25 * 60

PROMPT = """You review a household assistant's turns from one day. The assistant is
called Alfred; people ask him things in a chat, and he answers with a model that
calls tools (lights and devices, lists, reminders, search...).

Below: a day of counts, then the turns that code flagged, worst first. Each turn
has an id, its signals, how long it took, which tools it called in order, the
runner's events, the error a failed model call or tool reported in its own
words (when one failed), the message just before it in the chat (Alfred's
previous answer, or a reminder posted on its own), and the redacted request and
answer.
Line breaks in them are shown as ⏎. Signals:
- slow_action / slow_chat: took longer than that kind of turn should (an action
  is one or two steps in one system; it should take a few seconds).
- many_calls_action: called more tools than a one-system request needs.
- stop:<reason>: the runner stopped it (repeated_tool_calls, max_iterations...).
- event:<code>: the runner noticed something (parse = a tool call written as
  text, refused = a change refused, llm = an empty or failed model answer).
- thumbs_down, stopped: the person was not happy.
- correction, rephrase: a guess by a pattern -- the next message began with
  "no" or similar, or repeated the question. In casual conversation that is
  often play or banter, not a complaint: count it only when the next message
  shows the answer was wrong, and drop the turn otherwise.

Group the turns into at most {max_issues} issues, most important first. An issue
is one cause, not one turn: three slow light commands with the same detour are
one issue. For each, say plainly what happened (from the evidence only), the
likely cause, where a fix would go (a skill, a tool's description, a setting,
the router, a service), and a one-line fix idea. Name the tool or skill that
failed in `subject`, exactly as the turn's tools or events write it, or leave
it empty when the problem is not one tool's. When a turn has an error
line, that is the cause as the failing side stated it: name it, do not guess
around it. Do not invent facts the evidence does not show; say "unclear"
instead.

`severity` is "high" only when somebody could be harmed, something private
reached the wrong person, or something was done that nobody asked for and is
hard to undo: high wakes a person up, the rest waits to be seen again.

Write every text field in {language}. Answer with ONE JSON object and nothing else:
{{"summary": "<two sentences on the day>",
  "issues": [{{"title": "...", "episodes": ["<id>", ...], "what_happened": "...",
              "likely_cause": "...", "where": "...", "fix_idea": "...",
              "subject": "...", "severity": "high|medium|low"}}]}}

Counts:
{counts}

Flagged turns:
{episodes}
"""


def _worst_first(eps: list[dict]) -> list[dict]:
    weight = {"thumbs_down": 9, "correction": 7, "stopped": 6, "rephrase": 5}
    def score(e):
        s = sum(weight.get(x, 3 if x.startswith("stop:") else 2) for x in e.get("signals") or [])
        return (-s, -(e.get("latency_ms") or 0))
    return sorted((e for e in eps if e.get("signals") and not e.get("sampled")), key=score)


def _episode_text(e: dict) -> str:
    def clip(t):
        # Line breaks kept, visibly: an answer flattened to one line had its
        # buttons block read as "broken" when it was on lines of its own.
        t = " ⏎ ".join(" ".join(ln.split()) for ln in str(t or "").splitlines() if ln.strip())
        return t if len(t) <= TEXT_CLIP else t[:TEXT_CLIP] + " [...]"
    lat = f"{(e.get('latency_ms') or 0) / 1000:.1f}s" if e.get("latency_ms") else "?"
    lines = [f"- id {e['id']} | scope {e.get('scope') or 'chat'} | {lat} | "
             f"label {','.join(e.get('labels') or []) or '?'} | models {','.join(e.get('models') or [])}",
             f"  signals: {', '.join(e.get('signals') or [])}",
             f"  tools ({len(e.get('tools') or [])}): {', '.join(e.get('tools') or []) or 'none'}"]
    if e.get("events"):
        lines.append("  events: " + ", ".join(f"{k} x{v}" for k, v in e["events"].items()))
    for text in e.get("errors") or []:
        lines.append(f"  error: {clip(text)}")
    if e.get("before"):
        lines.append(f"  just before, in the chat: {clip(e['before'])}")
    if e.get("request"):
        lines.append(f"  asked: {clip(e['request'])}")
    if e.get("answer"):
        lines.append(f"  answered: {clip(e['answer'])}")
    if e.get("next"):
        lines.append(f"  then the person said: {clip(e['next'])}")
    fb = e.get("feedback") or {}
    if fb.get("note"):
        lines.append(f"  feedback note: {clip(fb['note'])}")
    return "\n".join(lines)


def counts_text(state: Path) -> str:
    parts = []
    for kind in ("usage", "stops", "events"):
        try:
            parts.append(M.KINDS[kind](state, days=1))
        except Exception as exc:  # noqa: BLE001 -- a count missing is not a review missing
            parts.append(f"({kind}: {exc})")
    return "\n\n".join(parts)


LANGUAGES = {"es": "Spanish", "en": "English"}


def build_prompt(eps: list[dict], counts: str, lang: str = "en") -> str:
    chosen = _worst_first(eps)[:MAX_EPISODES]
    return PROMPT.format(max_issues=MAX_ISSUES, counts=counts,
                         language=LANGUAGES.get(lang, "English"),
                         episodes="\n".join(_episode_text(e) for e in chosen) or "(none)")


def local_model(env_file: Path, port: int, model: str):
    """A caller for the Programmer's local model, or None without its key."""
    key = ""
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("PROGRAMMER_LOCAL_API_KEY="):
                key = line.split("=", 1)[1].strip()
    except OSError:
        return None
    if not key:
        return None

    def call(prompt: str) -> str:
        body = json.dumps({"model": model, "temperature": 0.2, "max_tokens": 4000,
                           "messages": [{"role": "user", "content": prompt}],
                           # Strata reasons unless told not to, and a review is
                           # not worth the minutes.
                           "reasoning_effort": "none"}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=body,
                                     headers={"Authorization": f"Bearer {key}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=MODEL_TIMEOUT_S) as r:
            return json.load(r)["choices"][0]["message"]["content"] or ""
    return call


PROGRAMMER_PREFIX = (
    "This is the nightly review of yesterday's turns, started by the 2am timer. Nobody is "
    "watching: change nothing, start no fix, run nothing that writes. You may read the code "
    "and the logs to find where each problem comes from -- that is what makes this review "
    "worth more than a guess. End your reply with the JSON below and nothing after it.\n\n")
POLL_S = 10


def programmer(port: int, secret: str, login: str, timeout_s: float = MODEL_TIMEOUT_S):
    """A caller that has the reader's Programmer write the review: one run in
    `opencode serve` on Go (CLAUDE.md: Go is for opencode serve, whoever
    starts the run), started and polled through the portal as that login."""
    import time

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    headers = {"X-Proxy-Secret": secret, "X-Proxy-User": login, "Content-Type": "application/json"}

    def ask(path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
            return json.load(r)

    def call(prompt: str) -> str:
        started = ask("/improve/api/review", {"prompt": PROGRAMMER_PREFIX + prompt})
        if not started.get("ok"):
            raise OSError(started.get("error") or "the Programmer did not start")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            time.sleep(POLL_S)
            state = ask(f"/improve/api/review/{started['turn']}")
            if state.get("done"):
                if state.get("error") and not state.get("text"):
                    raise OSError(str(state["error"]))
                return state.get("text") or ""
        raise TimeoutError("the Programmer's review did not finish in time")
    return call


def parse(answer: str, known_ids: set[str]) -> dict | None:
    """The model's JSON, held to the shape: known keys, known episode ids, at
    most MAX_ISSUES. None when there is no object in it at all."""
    m = re.search(r"\{.*\}", answer or "", re.S)
    if not m:
        return None
    try:
        doc = json.loads(m.group(0))
    except ValueError:
        return None
    issues = []
    for it in (doc.get("issues") or [])[:MAX_ISSUES]:
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        clean = {k: str(it.get(k) or "").strip()[:600] for k in ISSUE_KEYS if k != "episodes"}
        clean["episodes"] = [str(x) for x in (it.get("episodes") or []) if str(x) in known_ids][:10]
        if clean["severity"] not in SEVERITIES:
            clean["severity"] = "medium"
        issues.append(clean)
    return {"summary": str(doc.get("summary") or "").strip()[:800], "issues": issues}


def code_only(eps: list[dict]) -> dict:
    """The review without a model: one issue per kind of signal, with the turns
    that carry it. Plainer, and never wrong about what happened."""
    flagged = _worst_first(eps)
    by: dict[str, list[dict]] = {}
    for e in flagged:
        by.setdefault(e["signals"][0], []).append(e)
    issues = [{"title": f"{sig}: {len(es)} turn(s)", "episodes": [e["id"] for e in es[:10]],
               "what_happened": "; ".join(f"{(e.get('latency_ms') or 0) / 1000:.0f}s, "
                                          f"{len(e.get('tools') or [])} calls" for e in es[:5]),
               "likely_cause": "unclear (no model ran)", "where": "", "fix_idea": "",
               # A person's own thumb. A correction is a pattern's guess.
               "subject": sig, "severity": "high" if sig == "thumbs_down" else "medium"}
              for sig, es in sorted(by.items(), key=lambda kv: -len(kv[1]))][:MAX_ISSUES]
    sig = Counter(s for e in flagged for s in e["signals"])
    return {"summary": f"{len(flagged)} turn(s) flagged"
                       + (f": {', '.join(f'{k} {v}' for k, v in sig.most_common(5))}." if sig else "."),
            "issues": issues}


def review(eps: list[dict], state: Path, model=None, lang: str = "en") -> dict:
    """The day's report: the model's, held to shape, or code only when there
    is no model, it failed, or it answered something that is not the shape."""
    flagged = _worst_first(eps)
    if not flagged:
        return {"summary": "Nothing flagged: no failed, slow or corrected turns.", "issues": [],
                "source": "code", "flagged": 0}
    out, why = None, ""
    if model is not None:
        try:
            out = parse(model(build_prompt(eps, counts_text(state), lang)),
                        {e["id"] for e in flagged})
            why = "" if out else "the model's answer was not the JSON asked for"
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, ValueError) as exc:
            why = f"the model did not answer ({type(exc).__name__})"
    if not out or not out["issues"]:
        out = code_only(eps)
        out["source"] = "code"
        if why:
            out["note"] = why
    else:
        out["source"] = "model"
    out["flagged"] = len(flagged)
    return out


def markdown(day: str, rep: dict) -> str:
    lines = [f"# Alfred, {day}", "", rep.get("summary") or "", ""]
    if rep.get("note"):
        lines += [f"_{rep['note']}; this is the code-only review._", ""]
    for i, it in enumerate(rep.get("issues") or [], 1):
        lines.append(f"## {i}. {it['title']} ({it['severity']})")
        for k, label in (("what_happened", "What happened"), ("likely_cause", "Likely cause"),
                         ("where", "Where"), ("fix_idea", "Fix idea")):
            if it.get(k):
                lines.append(f"- **{label}:** {it[k]}")
        if it.get("episodes"):
            lines.append(f"- Turns: {', '.join(it['episodes'])}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write(d: Path, day: str, rep: dict) -> Path:
    out = d / "reviews"
    out.mkdir(exist_ok=True)
    os.chmod(out, 0o700)
    for name, text in ((f"{day}.json", json.dumps(rep, ensure_ascii=False, indent=1)),
                       (f"{day}.md", markdown(day, rep))):
        tmp = out / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(out / name)
    return out / f"{day}.md"


# --- delivery -------------------------------------------------------------------

def recipient(cfg: dict) -> str:
    """The login the morning summary goes to: `assistant.improve.review.to`.
    Empty means the review is written to files and goes nowhere -- a house
    that never said who reads it is not sent one."""
    review_cfg = (((cfg.get("assistant") or {}).get("improve") or {}).get("review") or {})
    return str(review_cfg.get("to") or "").strip()


def portal(port: int, secret: str, login: str):
    """POST to the portal as *login*, the way Alfred's own background messages
    reach it (the proxy headers). Loopback, with the portal's own certificate."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def post(path: str, body: dict) -> dict:
        req = urllib.request.Request(
            f"https://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
            headers={"X-Proxy-Secret": secret, "X-Proxy-User": login,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
            return json.load(r)
    return post


def issue_context(day: str, it: dict) -> str:
    return "\n".join([f"From the nightly review of {day}.", ""]
                     + [f"{label}: {it[k]}" for k, label in (
                         ("what_happened", "What happened"), ("likely_cause", "Likely cause"),
                         ("where", "Where"), ("fix_idea", "Fix idea")) if it.get(k)]
                     + ([f"Turns (ids in the improve inbox, {day}.jsonl): "
                         + ", ".join(it["episodes"])] if it.get("episodes") else []))


def findings(day: str, rep: dict, eps: list[dict]) -> list[dict]:
    """The report's issues as evidence. The tool one names is believed when
    its own turns used it; a name from anywhere else is a guess."""
    by_id = {e["id"]: e for e in eps}
    out = []
    for it in rep.get("issues") or []:
        cited = [by_id[x] for x in it.get("episodes") or [] if x in by_id]
        subject = it.get("subject") or ""
        if rep.get("source") != "code" and N._norm(subject) not in N.names_in(cited):
            subject = ""
        out.append({"title": " ".join(it["title"].split()), "severity": it["severity"],
                    "cause": N.cause_of(it["title"], subject), "detail": issue_context(day, it)})
    return out


def deliver(day: str, today: str, rep: dict, login: str, post, report_path: Path,
            rows: list[dict], eps: list[dict], t, quiet: bool = False) -> dict:
    """Put the night's findings on the requests in *rows* (nightly.py), close
    the stale, and -- when something the person is to be shown was seen again
    -- send one message with the whole list, most frequent first. Counts."""
    touched = N.take(findings(day, rep, eps), rows, day)
    stale = N.expire(rows, day)
    new = [r for r in rows if r["id"] is None]
    got = post("/improve/api/nightly", N.changes(rows, t))
    if not got.get("ok"):
        raise OSError(got.get("error") or "the portal did not store the night's findings")
    for r, rid in zip(new, got["ids"]):
        r["id"] = rid
    out = {"new": len(new), "again": len(touched) - len(new), "stale": len(stale), "sent": False}
    if any(N.due(r) for r in touched) or quiet:
        lines = [f"**{t('improve.nightly_title', day=day)}**", "", rep.get("summary") or ""]
        if rep.get("note"):
            lines += ["", f"_{rep['note']}._"]
        lines += ["", N.list_text(rows, got.get("cards") or {}, t), "", f"`{report_path}`"]
        conv = int(time.time() * 1000)
        post("/chat/agent-event", {"type": "message", "text": "\n".join(lines),
                                   "chat_id": f"homeweb:{login}:{today}:{conv}"})
        out["sent"] = True
    return out
