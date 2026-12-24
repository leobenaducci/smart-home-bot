"""The rules a fix is held to that can be checked by code (docs/RULES.md has
all of them):

* **No leak.** What a commit adds is compared with this machine's real
  credentials, the user store's logins, e-mails and phones, and key-shaped
  strings -- the publish gate's own values (deploy/publish_check.py) -- in
  every repository, a plugin's included. It says which kind of value and
  where, never the value.
* **A code change comes with a test.** Changing code and no test is refused;
  documentation, prompts and configuration are not code.
* **Publishing and deploying are the person's to ask for.** Read from the fix
  request's own conversation: their latest message after the fix's last commit
  must ask for it, in words, or be a yes to the Programmer asking about it --
  or they said it ahead ("publish and deploy if it passes"), which stands for
  the next commit alone, for AHEAD_H hours, if that commit passed its checks
  and touches only files they had been shown.

Only what the person sent counts: the portal stamps a message `typed` when it
came from their own signed-in page, and never when an assistant's token, the
nightly review or the portal itself wrote it. A message without the stamp is
not read, whatever its role says. Words are read narrowly on purpose: a
question, a "not yet", or a condition other than the checks passing is not an
approval, and the cost of being wrong that way is one more question.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import work as W  # noqa: E402

CODE = re.compile(r"\.(py|js|mjs|ts|html|sh|php|go|rs|c|cpp|ino)$")
TEST = re.compile(r"(^|/)(tests?/|test_[^/]*|[^/]*_test\.[a-z]+$|[^/]*\.test\.[a-z]+$)")
# In the Programmer's question, any form of the word; in the person's own
# message, only one that asks for it ("deploy", never "deployed").
PUBLISH = re.compile(r"\b(public|publiqu|publish|merge)", re.I)
DEPLOY = re.compile(r"\b(despleg|desplieg|deploy)", re.I)
ASKS = {
    "publish": r"(?:publish|merge|publ[ií]c(?:a|á|ar)(?:l[oa]s?)?|publiquen?(?:l[oa]s?)?)",
    "deploy": r"(?:deploy|deploye[aá]r?(?:l[oa]s?)?|despleg(?:a|á|ar)(?:l[oa]s?)?|"
              r"despli[eé]ga(?:l[oa]s?)?)",
}
_VERB = re.compile(rf"(?<![\w-])(?:(?P<publish>{ASKS['publish']})|(?P<deploy>{ASKS['deploy']}))(?![\w-])",
                   re.I)
YES = re.compile(r"^\s*(s[ií]|yes|dale|ok|okay|de una|hacelo|adelante|claro)\b", re.I)
# What may come before the verb in "yes, go ahead and publish": anything else
# ("the deploy", "I saw it publish") is talking about it, not asking for it.
_LEAD = frozenset(
    "yes si sí ok okay dale claro great perfect good perfecto listo bien please por favor porfa now "
    "ahora go ahead adelante and y e then entonces just also también tambien you can may podés podes "
    "puedes commit commitea commiteá commiteala commitealo test automatically automáticamente "
    "automaticamente".split())
_AND = frozenset(("and", "y", "then", "entonces"))
_ABOUT = re.compile(r"\s+(?:fail\w*|fall\w*|is|was|isn'?t|has|button|command|step|script|error\w*|log\w*)\b",
                    re.I)
_NOT = re.compile(r"\b(?:no|not|don'?t|dont|never|nor|without|cannot|can'?t|won'?t|wait|hold|stop|yet|sin|"
                  r"nunca|ni|tampoco|todav[ií]a|a[uú]n|esper[aáe]\w*)\b", re.I)
_WITHDRAW = re.compile(
    r"^\s*(?:no\s*[.!]*$|(?:wait|hold (?:on|off|it)|stop|not (?:yet|now)|cancel|never ?mind|esper[aáe]\w*|"
    r"pará|fren[aá]|todav[ií]a no|a[uú]n no|ahora no|cancel[aá](?:l[oa])?)\b|par[aá]\s*[.!]*$)", re.I)
_LATER = re.compile(r"\b(?:tomorrow|later|tonight|ma[ñn]ana|m[aá]s tarde|despu[eé]s|luego|next week)\b", re.I)
_IF = re.compile(r"\b(?:if|when|once|unless|until|after|before|as soon as|provided|si|cuando|apenas|una vez|"
                 r"hasta|salvo|antes|siempre que)\b", re.I)
# The one condition an approval may carry is the one the code checks anyway.
_PASSES = frozenset("pass passes passed pasa pasan pase pasen green verde ok done ready finished listo lista "
                    "committed commiteado".split())
_CHECKS = _PASSES | frozenset(
    "it its it's you you're everything all the that this they both and y then is are a que test tests bench benchmark "
    "suite suites check checks todo todos toda todas los las el la lo prueba pruebas está esta esté este "
    "están estan estén en".split())
# How long an approval given ahead stands. A fix's suites and one benchmark,
# before and after, took 45 minutes on 2026-12-19; twice that with a repair in
# between, and a wait for the card, is still well inside six hours. Longer
# would let a yes said over dinner ship something the next morning, when the
# house is using it and nobody remembers having said it.
AHEAD_H = 6
SPACE_DIRS = ("programmer", "programador")
# The first line of a fix request's opening message (the portal's
# `_improve_prompt`): never an answer from the person.
OPENING = re.compile(r"Fix request #\d+, (made from this conversation|asked of Alfred):")


def _added(path: Path) -> list[tuple[str, str]]:
    """(file, line) for what the worktree adds against its HEAD, untracked
    files included -- a new file is added lines too."""
    import publish_check  # noqa: PLC0415
    out = publish_check.added_lines(W._git(path, "diff", "HEAD", "--no-color", "--text",
                                           check=False))
    for status, name in W._changed(path):
        if status.strip() == "??" and (path / name).is_file():
            try:
                text = (path / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out += [(name, line) for line in text.splitlines()]
    return out


def leaks(path: Path, cfg: dict) -> list[str]:
    """Which kinds of real value the change adds, and where."""
    import publish_check  # noqa: PLC0415
    paths = cfg.get("paths") or {}
    envs = [W.ROOT / "secrets" / "smart-home-bot.env"]
    if paths.get("config"):
        envs.append(Path(paths["config"]) / "smart-home-bot.env")
    needles = {**publish_check.env_values(envs),
               **publish_check.user_values(str(paths.get("state") or ""))}
    lines = _added(path)
    found = []
    for value, label in needles.items():
        where = sorted({f for f, line in lines if value in line})
        if where:
            found.append(f"{label} in {', '.join(where[:5])}")
    for pattern, label in publish_check.KEY_SHAPES:
        rx = re.compile(pattern)
        where = sorted({f for f, line in lines if rx.search(line)})
        if where:
            found.append(f"{label} in {', '.join(where[:5])}")
    return found


def needs_test(files: list[str]) -> str | None:
    code = [f for f in files if CODE.search(f) and not TEST.search(f)]
    if code and not any(TEST.search(f) for f in files):
        return (f"it changes code ({', '.join(code[:4])}) and no test: add or change the "
                f"test that shows the fix works")
    return None


def _conversation(state: Path, login: str, conv: int) -> list[dict]:
    """The fix request's Programmer conversation, across the days it spans."""
    msgs: list[dict] = []
    base = state / "home-core" / "history" / login
    for d in SPACE_DIRS:
        for f in sorted((base / d).glob("*.json")) if (base / d).is_dir() else []:
            try:
                day = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            msgs += [m for m in day if isinstance(m, dict) and m.get("conv") == conv]
    return sorted(msgs, key=lambda m: m.get("ts") or 0)


def _own_words(text: str) -> str:
    """What is left of a message without what it quotes: code, quoted lines
    and phrases, the chat's blocks, and the names of attached files."""
    text = re.sub(r"```.*?(?:```|\Z)|:::.*?(?:\n:::|\Z)|📎.*", " ", text or "", flags=re.S)
    text = re.sub(r"^\s*>.*$", " ", text, flags=re.M)
    return re.sub(r"`[^`\n]*`|\"[^\"\n]*\"|“[^”]*”|«[^»]*»", " ", text).replace("’", "'")


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.;!?])\s+|\n+|,?\s+(?:but|pero|aunque)\s+", text) if s.strip()]


def _conditions_ok(sentence: str) -> bool:
    """Whether every condition in it is the checks passing. *Every* word of
    one has to be known: "if it passes and Mora agrees" is not."""
    sentence = re.sub(r"^\s*s[ií]\s*,", " ", sentence, flags=re.I)
    found = list(_IF.finditer(sentence))
    if found and _NOT.search(sentence):
        return False
    for m in found:
        if re.match(r"unless|until|before|after|hasta|salvo|antes", m.group(0), re.I):
            return False
        tail = sentence[m.end():]
        verb = _VERB.search(tail)
        words = re.findall(r"[\w']+", re.split(r"[,:(]", tail[:verb.start()] if verb else tail)[0].lower())
        if not set(words) & _PASSES or set(words) - _CHECKS:
            return False
    return True


def verdict(text: str) -> dict:
    """What a person's message says about publishing and deploying: True (do
    it), False (do not), None (says nothing about it). Later words win."""
    out: dict = {"publish": None, "deploy": None}
    for sentence in _sentences(_own_words(text)):
        if sentence.rstrip(" *_)").endswith("?") or "¿" in sentence:
            continue
        ok = _conditions_ok(sentence) and not _LATER.search(sentence)
        for part in sentence.split(","):
            if _NOT.search(part) and (PUBLISH.search(part) or DEPLOY.search(part)):
                out["deploy"] = False           # nothing unpublished is deployed
                if PUBLISH.search(part):
                    out["publish"] = False
                continue
            verbs = list(_VERB.finditer(part))
            if not verbs and _WITHDRAW.search(part):
                out = {"publish": False, "deploy": False}
            for m in verbs:
                lead = re.findall(r"[\w']+", _IF.sub(" ", _VERB.sub(" ", part[:m.start()])).lower())
                asks = set(lead) <= _LEAD | _CHECKS or lead[-1] in _AND
                if asks and not _ABOUT.match(part[m.end():]):
                    # A condition nobody here can check takes back an earlier yes.
                    out[m.lastgroup] = ok
    if out["deploy"] and out["publish"] is None:
        out["publish"] = True                   # only what is published can be deployed
    return out


def _yes_to(said: str, asked: str, want: re.Pattern) -> bool:
    """A plain yes to the Programmer's own question about it. Not a "yes, but",
    and not to a message that only mentions publishing."""
    said = re.sub(r"^\s*si\b", "sí", _own_words(said), flags=re.I)
    if not YES.search(said) or "?" in said or _NOT.search(said) or _IF.search(said) \
            or _LATER.search(said) or re.search(r"\b(?:but|pero|aunque|first|primero|antes)\b", said, re.I):
        return False
    return any(q.rstrip(" *_)").endswith("?") and want.search(q)
               and not re.search(r"\b(?:or|o|u)\b", q, re.I)
               for q in re.split(r"(?<=[.!?])\s+|\n+", asked[-600:]))


def _typed_ms(m: dict) -> int:
    """When the person sent *m*, by the portal's clock, or 0 for a message no
    person sent. A publish asked for in the chat is relayed here by the portal
    with the person's own words beside it (`said`)."""
    said = m.get("said") if isinstance(m.get("said"), dict) else m
    t = said.get("typed")
    return t if m.get("role") == "user" and type(t) is int and t > 0 \
        and not OPENING.match(str(said.get("text") or "").lstrip()) else 0


def _said(m: dict) -> str:
    return str((m.get("said") if isinstance(m.get("said"), dict) else m).get("text") or "")


def _by_person(msgs: list[dict]) -> list[dict]:
    return sorted((m for m in msgs if _typed_ms(m)), key=_typed_ms)


def approved(state: Path, login: str, conv: int, since_ms: int, what: str) -> bool:
    """Whether the person's latest word in the conversation, after *since_ms*,
    asks for *what* ("publish" or "deploy")."""
    msgs = _conversation(state, login, conv)
    mine = [m for m in _by_person(msgs) if _typed_ms(m) > since_ms]
    if not mine:
        return False
    last = mine[-1]
    says = verdict(_said(last))[what]
    if says is not None:
        return says
    # "Sí" to the Programmer's own "¿Lo publico?" -- the question it answers.
    # A report delivered into the conversation (`ev`) is not the Programmer's.
    if "said" in last:
        return False
    before = msgs[:next(i for i, m in enumerate(msgs) if m is last)]
    asked = next((m.get("text") or "" for m in reversed(before)
                  if m.get("role") == "bot" and not m.get("ev")), "")
    return _yes_to(_said(last), asked, PUBLISH if what == "publish" else DEPLOY)


def _shown(text: str, name: str, tree: list[str]) -> bool:
    """Whether *text* names the file *name*: its path, or the end of it when no
    other file in the repository ends the same way ("app.py" names none). As a
    diff writes it (`a/…`) or inside the worktree counts too."""
    parts = name.split("/")
    for i in range(len(parts)):
        end = "/".join(parts[i:])
        if i and sum(1 for f in tree if f == end or f.endswith("/" + end)) != 1:
            return False
        if re.search(rf"(?:(?<![\w./-])(?:[ab]/)?|/work/[\w.-]+/){re.escape(end)}(?![\w/-]|\.\w)", text):
            return True
    return False


def ahead(state: Path, login: str, conv: int, rid: str, path: Path, ref: str, what: str,
          unproven=None, now_ms: int | None = None) -> str | None:
    """None when an approval given before the fix was committed covers it;
    otherwise why not, or "" when there is none to speak of."""
    msgs = _conversation(state, login, conv)
    # In this conversation only: one relayed from the chat is about a fix made.
    mine = [(m, verdict(_said(m))[what]) for m in _by_person(msgs) if "said" not in m]
    last = next(((m, v) for m, v in reversed(mine) if v is not None), None)
    if not last or not last[1]:
        return ""
    at = _typed_ms(last[0])
    log = W._git(path, "log", "--format=%H %at", "--fixed-strings",
                 f"--grep=Fix request #{rid}, made in the Programmer.", ref, check=False)
    since = [c for c, t in (ln.split() for ln in log.splitlines()) if int(t) * 1000 > at]
    if not since:
        return ""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if now_ms - at > AHEAD_H * 3600 * 1000:
        return f"they asked for it more than {AHEAD_H} hours ago, before this commit"
    if len(since) > 1:
        return ("what they said ahead stood for the next commit alone, and there are "
                f"{len(since)} since")
    commit = since[0]
    if commit != W._git(path, "rev-parse", ref):
        return "the fix's branch has other work on top of the commit they asked for ahead"
    files = W._git(path, "diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r",
                   commit).splitlines()
    tree = W._git(path, "ls-tree", "-r", "--name-only", commit).splitlines()
    text = "\n".join(str(m.get("text") or "") for m in msgs
                     if m.get("role") == "bot" and not m.get("ev") and (m.get("ts") or 0) < at)
    other = [f for f in files if not _shown(text, f, tree)]
    if other:
        return ("they asked for it before the commit, and it changes files that were in no plan or "
                "diff they had been shown: " + ", ".join(other))
    why = unproven(commit, files) if unproven else ["nothing says its tests passed"]
    return "they asked for it if it passes, and " + "; ".join(why) if why else None


def request_of(state: Path, rid: str) -> tuple[str, int] | None:
    """(login, conv) of fix request *rid*, from the portal's database."""
    import sqlite3  # noqa: PLC0415
    db = state / "home-core" / "data" / "improve.db"
    if not db.exists():
        return None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT username, conv FROM improve_requests WHERE id = ?",
                          (int(rid),)).fetchone()
    finally:
        con.close()
    return (row[0], int(row[1])) if row and row[1] else None


def require_approval(state: Path, rid: str, path: Path, what: str, ref: str = "HEAD",
                     unproven=None) -> None:
    """Refuse unless the person asked for *what*: after the fix's last commit,
    or ahead of it (`ahead`). *unproven*: which checks that commit lacks."""
    who = request_of(state, rid)
    if not who:
        raise W.WorkError(f"fix request #{rid} has no conversation to read an approval from")
    # When the fix was written (author date), not when it was last applied:
    # publishing rebases a fix whose checkout moved on, which re-dates every
    # commit, and the person's yes to the change would then read as given
    # "before" it -- a second yes for the same fix. What a rebase changes is
    # what it was tested with, and publish asks for the tests again for that.
    last_commit = int(W._git(path, "log", "-1", "--format=%at", ref, check=False) or 0) * 1000
    if not last_commit:
        raise W.WorkError(f"fix request #{rid} has no commit to approve")
    if approved(state, who[0], who[1], last_commit, what):
        return
    why = ahead(state, who[0], who[1], rid, path, ref, what, unproven)
    if why is not None:
        raise W.WorkError(f"not asked to {what}: "
                          + (why or f"the person has not asked for it in #{rid}'s conversation "
                                    f"since the last commit")
                          + ". Show them the change and ask.")
