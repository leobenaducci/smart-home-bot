"""What the nightly review found, kept as one request per cause.

    improve group             the open nightly requests with the same cause, as a plan
    improve group --apply     carry it out

Until 2026-12-24 every finding was a request of its own: 81 filed in a month,
44 still open, eight of them the same failing tool, and none ever opened. Now
a finding is evidence. It is added, with its night, to the request that has its
cause; the person is shown a cause once it has been seen on SHOW_NIGHTS
different nights, or at once when it is severe; and one nobody has seen for
STALE_DAYS closes itself, to be reopened if it comes back.

**The same cause** is decided by code, on the one thing that is written the
same way every night: the name of what failed. A model words a title freshly
each time -- "read_file fails before the weather", "the greeting passes a call
to read_file as a path" -- but `read_file` is `read_file`. So each finding gets
one name (`cause_of`), and two findings are the same when the names are equal.
That is an equality, so a group cannot drift the way "similar to something in
it" does. A finding with nothing to name is compared by the words of its title,
and only a clear overlap counts. The mistake left is putting two problems of
one tool together, and each night keeps its own title in the request, where
that can be seen; the other mistake, asking a model whether two are alike,
gives a different answer every night and cannot be tested.

This decides; the portal, which owns improve.db, stores (`/improve/api/nightly`).
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from datetime import date, timedelta
from pathlib import Path

SHOW_NIGHTS = 3
STALE_DAYS = 14
# How long a request somebody closed still takes evidence, and reopens. Later
# than that it is a new problem with an old name.
RECENT_DAYS = 30
# The list is short on purpose: the rest is counted under it.
LIST_MAX = 5
# Every command goes through these: their name says nothing about the cause.
GENERIC = frozenset(("exec", "shell", "bash", "message"))
LIVE = ("open", "investigating")
# read_file, mcp_radio_call, HassTurnOn: a tool's name as a title carries it.
_NAME = re.compile(r"(?<![\w/.-])(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+|[A-Z][a-z]+(?:[A-Z][a-z]+){2,})(?![\w/-]|\.\w)")
_DATED = re.compile(r"\s*\(\d{4}-\d\d-\d\d\)\s*$")
_FAILED = re.compile(r"^(?:tool_error|refused|skill:\w+):([\w.-]+)$")


def _norm(name: str) -> str:
    return str(name or "").strip().strip("`").rsplit(":", 1)[-1].lower()


def _failed(episode: dict) -> set[str]:
    """The tools and skills the runner's codes say failed in a turn."""
    return {_norm(m.group(1)) for m in map(_FAILED.match, episode.get("events") or {}) if m}


def names_in(episodes: list[dict]) -> set[str]:
    """Every tool and skill the turns used, and every one that failed in them."""
    return {_norm(t) for e in episodes for t in e.get("tools") or []}.union(*map(_failed, episodes))


def cause_of(title: str, subject: str = "") -> str:
    """The one name a finding goes by: the only tool its title names, else the
    one the review named (*subject*). A title that names several, or none, is
    about a turn and not a tool -- "slow, and no answer" is not `read_file`'s
    problem because that failed in it too -- and is matched by its words."""
    named = {n for n in map(_norm, _NAME.findall(title)) if n}
    listed = any(re.search(rf"\b{re.escape(g)}\b", title.lower()) for g in GENERIC)
    if len(named - GENERIC) == 1 and not listed:
        return min(named - GENERIC)
    name = _norm(subject)
    return name if not named and name not in GENERIC else ""


def _words(title: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", title.lower()).encode("ascii", "ignore").decode()
    return set(re.findall(r"\w{4,}", plain))


def _alike(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) >= 3 and len(wa & wb) * 2 >= len(wa | wb)


def same(finding: dict, r: dict) -> bool:
    if not r["nightly"]:
        return _alike(finding["title"], r["title"])     # a person's words name tools in passing
    if finding["cause"] and r["cause"]:
        return finding["cause"] == r["cause"]
    return _alike(finding["title"], r["title"])


def nights(r: dict) -> list[str]:
    """The different nights it was seen on -- since it was last closed by
    somebody, for one that came back."""
    return sorted({e["day"] for e in r["evidence"] if e["day"] > r["closed_day"]})


def severe(r: dict) -> bool:
    return any(e["severity"] == "high" and e["day"] > r["closed_day"] for e in r["evidence"])


def due(r: dict) -> bool:
    """Whether the person is shown it."""
    return r["nightly"] and r["status"] in LIVE and (severe(r) or len(nights(r)) >= SHOW_NIGHTS)


def ranked(rows: list[dict]) -> list[dict]:
    """What the person is shown, most frequent first."""
    rows = sorted((r for r in rows if due(r)), key=lambda r: nights(r)[-1:], reverse=True)
    return sorted(rows, key=lambda r: -len(nights(r)))


def load(db: Path, login: str) -> list[dict]:
    """*login*'s requests with their evidence, oldest first. Read only. One
    filed before there was evidence is its own: the night it came from."""
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM improve_requests WHERE username = ? ORDER BY id", (login,))]
        try:
            seen = [dict(r) for r in con.execute(
                "SELECT request_id, day, title, severity FROM improve_evidence ORDER BY day")]
        except sqlite3.OperationalError:
            seen = []                                   # a portal from before evidence
    finally:
        con.close()
    out = []
    for r in rows:
        origin = r.get("origin") or ""
        title = _DATED.sub("", " ".join((r["problem"] or "").split()))
        ev = [{k: e[k] for k in ("day", "title", "severity")} for e in seen if e["request_id"] == r["id"]]
        day = origin[len("nightly:"):] if origin.startswith("nightly:") else ""
        if day and not any(e["day"] == day for e in ev):
            ev.insert(0, {"day": day, "title": title, "severity": ""})
        out.append({"id": r["id"], "status": r["status"], "nightly": bool(day), "title": title,
                    "conv": r.get("conv") or 0, "closed_day": r.get("closed_day") or "",
                    "note": r.get("note") or "", "evidence": ev,
                    "cause": r.get("cause") or (cause_of(title) if day else "")})
    return out


def _takes(r: dict, finding: dict, day: str) -> bool:
    """Whether *r* is somewhere *finding* may go."""
    if r["status"] in LIVE:
        return True
    if not r["nightly"] or r["status"] == "duplicate":
        return False                                    # its original takes it
    if r["status"] == "stale":
        return True
    if r["status"] == "wontfix" and finding["severity"] == "high":
        return False                                    # nobody said no to this one
    return r["closed_day"] >= (date.fromisoformat(day) - timedelta(days=RECENT_DAYS)).isoformat()


def _evidence(day: str, f: dict) -> dict:
    return {"day": day, "title": f["title"], "severity": f["severity"], "detail": f.get("detail", "")}


def take(findings: list[dict], rows: list[dict], day: str) -> list[dict]:
    """Put a night's *findings* -- {title, cause, severity, detail} -- on the
    requests in *rows*, adding one (id None) for each new cause. Changes *rows*;
    returns the requests that got something."""
    touched = []
    for f in findings:
        fits = [r for r in rows if _takes(r, f, day) and same(f, r)]
        r = min(fits, key=lambda r: (r["status"] not in LIVE, r["id"] or 1 << 60), default=None)
        if r is None:
            r = {"id": None, "status": "open", "nightly": True, "title": f["title"], "conv": 0,
                 "closed_day": "", "note": "", "evidence": [], "cause": f["cause"]}
            rows.append(r)
        came_back = (r["status"] == "stale" and all(day > e["day"] for e in r["evidence"])
                     or r["status"] in ("fixed", "obsolete", "closed") and day > r["closed_day"])
        if came_back:
            r["was"], r["status"] = r["status"], "open"
        r["evidence"].append(_evidence(day, f))
        r["cause"] = r["cause"] or (f["cause"] if r["nightly"] else "")
        r.setdefault("new", []).append(r["evidence"][-1])
        if r not in touched:
            touched.append(r)
    return touched


def expire(rows: list[dict], day: str) -> list[dict]:
    """Mark stale the open requests nothing was added to in STALE_DAYS before
    *day*. One the person opened is theirs to close."""
    last = (date.fromisoformat(day) - timedelta(days=STALE_DAYS)).isoformat()
    out = [r for r in rows if r["nightly"] and r["status"] == "open" and r["evidence"]
           and max(e["day"] for e in r["evidence"]) < last]
    for r in out:
        r["was"], r["status"] = "open", "stale"
    return out


def group(rows: list[dict]) -> list[tuple[dict, list[dict]]]:
    """(kept, the others) for every open request with the cause of an older
    one. The kept one takes their evidence. Changes *rows*."""
    out: list[tuple[dict, list[dict]]] = []
    for r in rows:
        if not r["nightly"] or r["status"] != "open" or r["conv"]:
            continue
        into = next((k for k in out if same(r, k[0])), None)
        if into is None:
            out.append((r, []))
            continue
        for e in r["evidence"]:
            into[0]["evidence"].append(e)
            into[0].setdefault("new", []).append(e)
        r["was"], r["status"], r["into"] = "open", "duplicate", into[0]["id"]
        into[1].append(r)
    return [(k, others) for k, others in out if others]


def changes(rows: list[dict], t) -> dict:
    """What the portal has to store for *rows* to be so. *t* is the
    translator: why a request closed or reopened is read by the person."""
    file, update = [], []
    for r in rows:
        if r["id"] is None:
            file.append({"title": r["title"], "cause": r["cause"], "shown": due(r), "evidence": r["new"]})
            continue
        if not r["nightly"] and "new" not in r:
            continue
        one = {"id": r["id"], "cause": r["cause"], "evidence": r.get("new", []), "shown": due(r)}
        if "was" in r:
            one["status"] = r["status"]
            one["note"] = {
                "stale": lambda: t("improve.nightly_stale", n=STALE_DAYS),
                "duplicate": lambda: t("improve.nightly_same", id=r["into"]),
                "open": lambda: t("improve.nightly_back", day=r["new"][-1]["day"],
                                  was=" ".join((r["was"] + ": " + r["note"]).split()).rstrip(": ")),
            }[r["status"]]()
        update.append(one)
    return {"file": file, "update": update}


def list_text(rows: list[dict], cards: dict, t) -> str:
    """The person's one list, most frequent first. A severe one is on it
    however few the nights."""
    every = ranked(rows)
    top = sorted(every, key=severe, reverse=True)[:max(LIST_MAX, sum(map(severe, every)))]
    lines = []
    for i, r in enumerate((r for r in every if r in top), 1):
        seen = nights(r)
        lines += ["", f"**{i}. {r['title']}**",
                  t("improve.nightly_seen", n=len(seen), day=seen[-1]) if len(seen) > 1
                  else t("improve.nightly_seen_once", day=seen[-1])]
        if cards.get(str(r["id"])):
            lines.append(cards[str(r["id"])])
    if len(every) > len(top):
        lines += ["", t("improve.nightly_more", n=len(every) - len(top))]
    return "\n".join(lines).strip()
